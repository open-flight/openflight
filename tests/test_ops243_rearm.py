"""Re-arm must not hang when the radar streams bytes continuously.

Reproduces the field failure where the OPS243 never presents a 200 ms
quiet gap after a capture (continuous dumps or streaming-mode fallback):
rearm_rolling_buffer's drain loop had no timeout, so the monitor thread
hung silently and the radar was never re-armed (blue dump light stays on).
"""

import threading
import time

import serial as pyserial

from openflight.ops243 import OPS243Radar


class ChattySerial:
    """Fake serial port that always has bytes waiting, forever."""

    def __init__(self):
        self.is_open = True
        self.writes = []

    @property
    def in_waiting(self):
        return 512

    def read(self, n):
        return b'{"speed": 12.3}\r\n' * 28

    def reset_input_buffer(self):
        pass

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        pass


def test_rearm_bails_out_when_bytes_never_stop():
    radar = OPS243Radar.__new__(OPS243Radar)
    radar.serial = ChattySerial()

    done = threading.Event()

    def rearm():
        radar.rearm_rolling_buffer(16)
        done.set()

    worker = threading.Thread(target=rearm, daemon=True)
    start = time.time()
    worker.start()
    # Drain budget is 5s; allow generous scheduling slack.
    finished = done.wait(timeout=10.0)
    elapsed = time.time() - start

    assert finished, (
        f"rearm_rolling_buffer still hung after {elapsed:.1f}s with a "
        "continuously-chatty serial port — drain loop has no timeout"
    )
    # Re-arm commands must still have been attempted (best-effort re-arm).
    assert any(b"PA" in w for w in radar.serial.writes)


class TimeoutWriteSerial:
    """Fake serial port whose writes time out (radar mid-dump, not reading)."""

    def __init__(self, fail_writes: bool):
        self.is_open = True
        self.writes = []
        self._fail_writes = fail_writes

    @property
    def in_waiting(self):
        return 0

    def read(self, n):
        return b""

    def reset_input_buffer(self):
        pass

    def write(self, data):
        if self._fail_writes:
            raise pyserial.SerialTimeoutException("Write timeout")
        self.writes.append(data)
        return len(data)

    def flush(self):
        pass


def test_rearm_write_timeout_returns_false_and_marks_pending():
    """A timed-out re-arm leaves the board idle: record it for the next cycle.

    Without the flag the board would sit unarmed forever and every later
    swing would be lost silently until a power cycle.
    """
    radar = OPS243Radar.__new__(OPS243Radar)
    radar._rolling_buffer_rearm_pending = False
    radar.serial = TimeoutWriteSerial(fail_writes=True)

    assert radar.rearm_rolling_buffer(16) is False
    assert radar.rolling_buffer_rearm_pending is True


def test_rearm_success_returns_true_and_clears_pending():
    radar = OPS243Radar.__new__(OPS243Radar)
    # Stale flag from an earlier failed re-arm.
    radar._rolling_buffer_rearm_pending = True
    radar.serial = TimeoutWriteSerial(fail_writes=False)

    assert radar.rearm_rolling_buffer(16) is True
    assert radar.rolling_buffer_rearm_pending is False
    assert any(b"PA" in w for w in radar.serial.writes)
