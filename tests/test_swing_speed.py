"""Tests for swing speed training mode."""

from datetime import datetime, timedelta

from openflight.ops243 import Direction, SpeedReading
from openflight.swing_speed import SwingSpeedEvent, SwingSpeedMonitor


def test_build_event_uses_peak_outbound_speed_and_magnitude():
    """A completed swing window should report peak speed and peak magnitude."""
    monitor = SwingSpeedMonitor(trigger_threshold_mph=30)
    readings = [
        SpeedReading(
            speed=44.0,
            direction=Direction.OUTBOUND,
            magnitude=12,
            timestamp=100.00,
        ),
        SpeedReading(
            speed=88.4,
            direction=Direction.OUTBOUND,
            magnitude=36,
            timestamp=100.08,
        ),
        SpeedReading(
            speed=73.2,
            direction=Direction.OUTBOUND,
            magnitude=24,
            timestamp=100.13,
        ),
    ]

    event = monitor._build_event(  # pylint: disable=protected-access
        readings=readings,
        trigger_speed=44.0,
        swing_start=100.00,
        swing_end=100.13,
    )

    assert event.peak_speed_mph == 88.4
    assert event.trigger_speed_mph == 44.0
    assert round(event.duration_ms) == 130
    assert event.reading_count == 3
    assert event.peak_magnitude == 36
    assert event.mode == "swing-speed"


def test_session_stats_for_swing_speed_events():
    """Swing speed sessions should summarize rep count, best, average, and last."""
    monitor = SwingSpeedMonitor()
    monitor._events = [  # pylint: disable=protected-access
        SwingSpeedEvent(
            peak_speed_mph=95.0,
            timestamp=datetime.now(),
            duration_ms=320,
            reading_count=5,
            trigger_speed_mph=35.0,
        ),
        SwingSpeedEvent(
            peak_speed_mph=101.4,
            timestamp=datetime.now(),
            duration_ms=340,
            reading_count=7,
            trigger_speed_mph=37.0,
        ),
        SwingSpeedEvent(
            peak_speed_mph=99.2,
            timestamp=datetime.now(),
            duration_ms=300,
            reading_count=6,
            trigger_speed_mph=34.0,
        ),
    ]

    assert monitor.get_session_stats() == {
        "swing_count": 3,
        "best_speed_mph": 101.4,
        "avg_speed_mph": 98.5,
        "last_speed_mph": 99.2,
    }


def test_min_readings_default_rejects_single_spike():
    """The default gate should reject one-off hand-motion or noise spikes."""
    monitor = SwingSpeedMonitor()

    assert monitor.min_readings == 3
    assert monitor.max_speed_mph == 130.0
    assert monitor.single_reading_peak_mph == 60.0
    assert monitor.num_reports == 8
    assert monitor.end_quiet_ms == 1000.0
    assert monitor.rejected_cooldown_ms == 100.0


def test_connect_applies_threshold_to_radar_filter(monkeypatch):
    """Swing mode should not stream low-speed background readings from the OPS."""
    calls = []

    class FakeRadar:
        def __init__(self, port=None):
            self.port = port

        def connect(self):
            calls.append(("connect", None))

        def configure_for_swing_speed_training(self, min_speed_mph=None, num_reports=None):
            calls.append(("configure_for_swing_speed_training", (min_speed_mph, num_reports)))

    monkeypatch.setattr("openflight.swing_speed.OPS243Radar", FakeRadar)

    monitor = SwingSpeedMonitor(port="COM4", trigger_threshold_mph=45.0)

    assert monitor.connect() is True
    # Training owns its own radar setup; it must not route through the launch
    # monitor's configure_for_speed_trigger() (which hands off to the rolling
    # buffer), and the threshold/report count go in as arguments.
    assert calls == [
        ("connect", None),
        ("configure_for_swing_speed_training", (45.0, 8)),
    ]


def test_disconnect_restores_rolling_buffer_mode(monkeypatch):
    """Leaving swing speed mode should put the OPS back into launch-monitor mode."""
    calls = []

    class FakeRadar:
        def __init__(self, port=None):
            self.port = port

        def restore_rolling_buffer_mode(self):
            calls.append("restore_rolling_buffer_mode")

        def disconnect(self):
            calls.append("disconnect")

    monkeypatch.setattr("openflight.swing_speed.OPS243Radar", FakeRadar)

    monitor = SwingSpeedMonitor(port="COM4")
    monitor.disconnect()

    assert calls == ["restore_rolling_buffer_mode", "disconnect"]


def test_select_swing_reading_uses_fastest_outbound_candidate():
    """Swing speed should prefer the fastest outbound return, not the strongest one."""
    monitor = SwingSpeedMonitor(trigger_threshold_mph=45.0)
    readings = [
        SpeedReading(
            speed=56.0,
            direction=Direction.OUTBOUND,
            magnitude=1200.0,
        ),
        SpeedReading(
            speed=103.0,
            direction=Direction.OUTBOUND,
            magnitude=180.0,
        ),
        SpeedReading(
            speed=120.0,
            direction=Direction.INBOUND,
            magnitude=900.0,
        ),
    ]

    selected = monitor._select_swing_reading(readings)  # pylint: disable=protected-access

    assert selected is readings[1]


def test_select_swing_reading_rejects_speeds_above_configured_max():
    """Impossible high candidates from OPS multi-report mode should be ignored."""
    monitor = SwingSpeedMonitor(trigger_threshold_mph=70.0, max_speed_mph=125.0)
    readings = [
        SpeedReading(
            speed=143.4,
            direction=Direction.OUTBOUND,
            magnitude=90.0,
        ),
        SpeedReading(
            speed=104.1,
            direction=Direction.OUTBOUND,
            magnitude=220.0,
        ),
    ]

    selected = monitor._select_swing_reading(readings)  # pylint: disable=protected-access

    assert selected is readings[1]


def _make_event(number: int, profile_id: str = "") -> SwingSpeedEvent:
    """A deterministic swing rep for session-list mutation tests."""
    return SwingSpeedEvent(
        peak_speed_mph=95.0 + number,
        timestamp=datetime(2026, 1, 1, 12, 0, 0) + timedelta(seconds=number),
        duration_ms=300.0,
        reading_count=5,
        trigger_speed_mph=35.0,
        profile_id=profile_id,
    )


def test_delete_shot_removes_only_matching_rep():
    """Deleting a swing-speed UI row removes exactly the matching event."""
    monitor = SwingSpeedMonitor()
    first = _make_event(0)
    second = _make_event(1)
    monitor._record_event(first)  # pylint: disable=protected-access
    monitor._record_event(second)  # pylint: disable=protected-access

    assert monitor.delete_shot(first.timestamp.isoformat()) is True
    assert monitor.delete_shot("2020-01-01T00:00:00") is False
    assert monitor.get_events() == [second]


def test_clear_profile_rows_returns_removed_and_keeps_others():
    """Profile-scoped clear removes only the stamped reps and returns them."""
    monitor = SwingSpeedMonitor()
    doomed = _make_event(0, profile_id="doomed")
    keeper = _make_event(1, profile_id="keeper")
    monitor._record_event(doomed)  # pylint: disable=protected-access
    monitor._record_event(keeper)  # pylint: disable=protected-access

    removed = monitor.clear_profile_rows("doomed")

    assert removed == [doomed]
    assert monitor.get_events() == [keeper]


def test_concurrent_record_and_profile_clear_lose_no_reps():
    """Regression guard for the unlocked read-modify-write clear.

    The capture thread appends reps while a UI handler clears one profile;
    no appended rep may be lost and no exception may escape. The producer
    signals only after the first append, so the clearer cannot run a clear
    before any append exists. The clearer must overlap the append work
    itself: the producer waits for the clearer's first clear after every
    append, so a clear lands while appends are still in progress
    (asserted), and the producer stays alive so the clearer's loop
    condition holds.
    """
    import threading
    import time

    monitor = SwingSpeedMonitor()
    errors = []
    appending = threading.Event()
    first_clear = threading.Event()
    clear_stop = threading.Event()
    clears = [0]
    appends_before_first_clear = [None]

    def append_work():
        try:
            for number in range(300):
                monitor._record_event(  # pylint: disable=protected-access
                    _make_event(number, profile_id="keeper" if number % 2 else "doomed")
                )
                if number == 0:
                    # Signal only after the first append: the clearer cannot
                    # run a clear before any append exists.
                    appending.set()
                # Wait for the clearer's first clear after every append
                # (a no-op once it has landed), guaranteeing a clear overlaps
                # the append work; if it never comes, stop the clearer and
                # let the assertions fail.
                if first_clear.wait(timeout=5.0):
                    if appends_before_first_clear[0] is None:
                        appends_before_first_clear[0] = number + 1
                else:
                    clear_stop.set()
                    break
        except Exception as exc:  # pylint: disable=broad-except
            errors.append(exc)

    def clear_work():
        if not appending.wait(timeout=5.0):
            return
        try:
            while append_thread.is_alive() and not clear_stop.is_set():
                monitor.clear_profile_rows("doomed")
                clears[0] += 1
                first_clear.set()
                time.sleep(0.001)
        except Exception as exc:  # pylint: disable=broad-except
            errors.append(exc)

    append_thread = threading.Thread(target=append_work)
    clear_thread = threading.Thread(target=clear_work)
    clear_thread.start()
    append_thread.start()
    append_thread.join(timeout=10.0)
    clear_thread.join(timeout=10.0)

    assert errors == []
    assert appends_before_first_clear[0] is not None, "the clearer never cleared"
    assert appends_before_first_clear[0] < 300, (
        "the first clear landed only after the appends finished"
    )
    assert clears[0] > 0, "the clearer never overlapped with appends"
    monitor.clear_profile_rows("doomed")
    remaining = monitor.get_events()
    assert len(remaining) == 150
    assert all(event.profile_id == "keeper" for event in remaining)
