"""SoundTrigger recovers a board whose rolling-buffer re-arm failed.

``OPS243Radar.rearm_rolling_buffer`` records a write timeout instead of
failing silently (``rolling_buffer_rearm_pending``). An idle board ignores
HOST_INT pulses, so without recovery every later swing is lost until a power
cycle. These tests pin the recovery contract in SoundTrigger.wait_for_trigger:

1. A pending re-arm is recovered *before* the next wait, not after a wasted
   timeout on a board that can never trigger.
2. Repeated silent waits (a board that went idle for any reason) trigger a
   proactive re-arm after REARM_RETRY_AFTER_IDLE_TIMEOUTS.
3. Recovery failures never break the wait; the next cycle retries.
4. A timed-out housekeeping re-arm leaves the board marked pending.
"""

import json

from spin_synth import synth_capture

from openflight.rolling_buffer.processor import RollingBufferProcessor
from openflight.rolling_buffer.trigger import SoundTrigger


def _dump_response() -> str:
    # amplitude=400 ADC counts: the synth default (40) lands under the
    # MAGNITUDE_THRESHOLD=3 acceptance gate.
    i_samples, q_samples = synth_capture(rpm=3000, ball_speed_mph=80.0, amplitude=400.0)
    return "\n".join(
        [
            '{"sample_time": "964.003"}',
            '{"trigger_time": "964.105"}',
            json.dumps({"I": [int(v) for v in i_samples]}),
            json.dumps({"Q": [int(v) for v in q_samples]}),
        ]
    )


class RecoveryRadar:
    """Mock radar scripting trigger responses and re-arm outcomes."""

    def __init__(self, responses, *, rearm_results=None, rearm_error=None):
        self._responses = list(responses)
        self._rearm_results = list(rearm_results) if rearm_results else None
        self._rearm_error = rearm_error
        self.calls = []
        self.rolling_buffer_rearm_pending = False
        self.last_clock_sync = None
        self.last_hardware_trigger_first_byte_timestamp = None

    def wait_for_hardware_trigger(self, timeout, cancel_event=None, on_first_byte=None):
        self.calls.append("wait")
        return self._responses.pop(0) if self._responses else None

    def rearm_rolling_buffer(self, pre_trigger_segments):
        self.calls.append("rearm")
        if self._rearm_error is not None:
            raise self._rearm_error
        if self._rearm_results is not None:
            result = self._rearm_results.pop(0) if self._rearm_results else False
        else:
            result = True
        # Mirror the real radar: a timed-out re-arm leaves the board pending.
        self.rolling_buffer_rearm_pending = not result
        return result

    def read_clock_sync(self, samples=7, store=True, **kwargs):
        self.calls.append("clock_sync")
        return {"clock_sync_method": "no_valid_reads", "valid_samples": 0}


def test_pending_rearm_is_recovered_before_waiting():
    """The failed re-arm is retried up front, not after a wasted timeout."""
    radar = RecoveryRadar([_dump_response()])
    radar.rolling_buffer_rearm_pending = True  # previous cycle's re-arm timed out
    trigger = SoundTrigger()

    capture = trigger.wait_for_trigger(radar, RollingBufferProcessor(), timeout=1.0)
    trigger.finish_housekeeping()

    assert capture is not None, "synthetic swing should be accepted"
    assert radar.calls[0] == "rearm", f"recovery must re-arm before the wait; got {radar.calls}"
    assert radar.rolling_buffer_rearm_pending is False


def test_silent_timeouts_proactively_rearm_the_board():
    """Two consecutive silent waits mean the board is idle: re-arm it."""
    radar = RecoveryRadar([None, None, _dump_response()])
    trigger = SoundTrigger()

    assert trigger.wait_for_trigger(radar, RollingBufferProcessor(), timeout=1.0) is None
    assert "rearm" not in radar.calls, "one silent timeout is not yet a reason to re-arm"
    assert trigger.wait_for_trigger(radar, RollingBufferProcessor(), timeout=1.0) is None

    third = trigger.wait_for_trigger(radar, RollingBufferProcessor(), timeout=1.0)
    trigger.finish_housekeeping()

    assert third is not None
    assert radar.calls[:3] == ["wait", "wait", "rearm"], (
        f"a re-arm is due after REARM_RETRY_AFTER_IDLE_TIMEOUTS "
        f"({SoundTrigger.REARM_RETRY_AFTER_IDLE_TIMEOUTS}) silent waits, before the "
        f"next wait; got {radar.calls}"
    )
    assert radar.rolling_buffer_rearm_pending is False


def test_rearm_recovery_failure_does_not_break_the_wait():
    """A recovery re-arm that raises must not propagate out of wait_for_trigger."""
    radar = RecoveryRadar([None], rearm_error=OSError("serial write failed"))
    radar.rolling_buffer_rearm_pending = True
    trigger = SoundTrigger()

    # Must not raise, even though every recovery attempt fails.
    assert trigger.wait_for_trigger(radar, RollingBufferProcessor(), timeout=1.0) is None
    assert radar.calls == ["rearm", "wait", "rearm"], radar.calls


def test_timed_out_housekeeping_rearm_leaves_board_pending():
    """The next trigger cycle sees the flag and retries the re-arm."""
    radar = RecoveryRadar([_dump_response()], rearm_results=[False])
    trigger = SoundTrigger()

    capture = trigger.wait_for_trigger(radar, RollingBufferProcessor(), timeout=1.0)
    # Housekeeping's re-arm times out: deferred, not an error to propagate.
    assert trigger.finish_housekeeping() is True

    assert capture is not None
    assert radar.rolling_buffer_rearm_pending is True, (
        "a deferred re-arm must stay recorded so the next cycle retries it"
    )


def test_rearm_recovery_defers_while_carryover_awaits_delivery():
    """Re-arming over an undelivered carryover would drain its dump tail.

    The wait delivers the carried capture instead; the post-capture
    housekeeping re-arm follows, so the board is re-armed right after.
    """
    radar = RecoveryRadar([_dump_response()])
    radar.rolling_buffer_rearm_pending = True
    radar.rearm_carryover = b'{"sample_time": "964.003"}'
    trigger = SoundTrigger()

    capture = trigger.wait_for_trigger(radar, RollingBufferProcessor(), timeout=1.0)
    trigger.finish_housekeeping()

    assert capture is not None
    assert radar.calls == ["wait", "clock_sync", "rearm"], (
        f"recovery must defer to the carryover delivery and let housekeeping "
        f"re-arm afterwards; got {radar.calls}"
    )
    assert radar.rolling_buffer_rearm_pending is False


def test_rearm_due_after_idle_timeouts_still_defers_to_carryover():
    """The proactive re-arm must not drain a carryover capture either."""
    radar = RecoveryRadar([None, None, None, _dump_response()])
    radar.rearm_carryover = b'{"sample_time": "964.003"}'
    trigger = SoundTrigger()

    for _ in range(SoundTrigger.REARM_RETRY_AFTER_IDLE_TIMEOUTS + 1):
        assert trigger.wait_for_trigger(radar, RollingBufferProcessor(), timeout=1.0) is None

    assert "rearm" not in radar.calls, (
        f"re-arm is due after idle timeouts but a carryover awaits delivery; got {radar.calls}"
    )
