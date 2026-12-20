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
    # A write timeout must not invent a carryover: nothing was read.
    assert radar.rearm_carryover is None


def test_rearm_success_returns_true_and_clears_pending():
    radar = OPS243Radar.__new__(OPS243Radar)
    # Stale flag from an earlier failed re-arm.
    radar._rolling_buffer_rearm_pending = True
    radar.serial = TimeoutWriteSerial(fail_writes=False)

    assert radar.rearm_rolling_buffer(16) is True
    assert radar.rolling_buffer_rearm_pending is False
    assert any(b"PA" in w for w in radar.serial.writes)


# --- Capture-aware re-arm (carryover) -------------------------------------
#
# A swing during the re-arm is a capture, not noise: the first PA re-arms
# the board, so a fresh dump can start while we drain or write. Destroying
# it (reset_input_buffer) leaves a markerless tail the next wait rejects,
# losing the shot AND leaving the board idle until timeout recovery.


_DUMP_HEAD = (
    b'{"sample_time":946.077}\r\n{"trigger_time":946.145}\r\n{"I":[2168,2187,2155,2154]}\r\n'
)


def _carryover_radar(serial_obj):
    radar = OPS243Radar.__new__(OPS243Radar)
    radar._rolling_buffer_rearm_pending = False
    radar._rearm_carryover = None
    radar._rearm_carryover_first_byte = None
    radar.serial = serial_obj
    return radar


class FreshCaptureDrainSerial:
    """The re-arm drain reads a fresh dump head, then the line goes quiet."""

    def __init__(self, dump_head: bytes):
        self.is_open = True
        self.writes = []
        self.resets = 0
        self._queue = [dump_head]

    @property
    def in_waiting(self):
        return sum(len(chunk) for chunk in self._queue)

    def read(self, _n):
        out = b"".join(self._queue)
        self._queue.clear()
        return out

    def reset_input_buffer(self):
        self.resets += 1

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        pass


class CaptureInWindowSerial:
    """Quiet during the drain; a fresh dump starts during the write window.

    The window opens on the third write (the reactivation PA), so the dump
    arrives after the board was re-armed by our own command sequence.
    """

    def __init__(self, dump_head: bytes):
        self.is_open = True
        self.writes = []
        self.resets = 0
        self._dump = dump_head
        self._window_open = False

    @property
    def in_waiting(self):
        return len(self._dump) if self._window_open else 0

    def read(self, _n):
        out = self._dump
        self._dump = b""
        return out

    def reset_input_buffer(self):
        self.resets += 1

    def write(self, data):
        self.writes.append(data)
        if len(self.writes) >= 3:
            self._window_open = True

    def flush(self):
        pass


class SplitMarkerDrainSerial:
    """The capture marker arrives split across two drain reads."""

    def __init__(self, chunks):
        self.is_open = True
        self.writes = []
        self.resets = 0
        self._chunks = list(chunks)

    @property
    def in_waiting(self):
        return len(self._chunks[0]) if self._chunks else 0

    def read(self, n):
        if not self._chunks:
            return b""
        return self._chunks.pop(0)[:n]

    def reset_input_buffer(self):
        self.resets += 1

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        pass


class StreamingCaptureSerial:
    """Continuously streaming bytes that contain a capture marker."""

    def __init__(self):
        self.is_open = True
        self.writes = []
        self.resets = 0

    @property
    def in_waiting(self):
        return 512

    def read(self, n):
        chunk = b'noise {"sample_time":1.0}\r\n'
        return chunk + b"." * max(0, n - len(chunk))

    def reset_input_buffer(self):
        self.resets += 1

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        pass


def test_fresh_capture_during_drain_is_carried_over_not_discarded():
    """A swing during the drain must survive: re-arm defers, capture is stashed.

    Regression: reset_input_buffer destroyed the fresh dump head; the next
    wait saw a markerless tail, rejected it, and the board sat idle until
    timeout recovery.
    """
    radar = _carryover_radar(FreshCaptureDrainSerial(_DUMP_HEAD))

    assert radar.rearm_rolling_buffer(16) is False
    assert radar.rolling_buffer_rearm_pending is True
    assert radar.rearm_carryover == _DUMP_HEAD
    # The board was mid-dump: no PA/S# writes, no reset.
    assert radar.serial.writes == []
    assert radar.serial.resets == 0


def test_fresh_capture_during_rearm_window_is_carried_over():
    """The first PA re-arms the board: a swing during the write window starts
    a dump whose head must not be reset away."""
    serial = CaptureInWindowSerial(_DUMP_HEAD)
    radar = _carryover_radar(serial)

    assert radar.rearm_rolling_buffer(16) is False
    assert radar.rolling_buffer_rearm_pending is True
    assert radar.rearm_carryover == _DUMP_HEAD
    assert serial.resets == 0
    # The write phase did run — that is exactly what armed the board.
    assert any(b"PA" in w for w in serial.writes)


def test_marker_split_across_drain_reads_is_still_detected():
    """A marker straddling two reads must be recognized, not drained away."""
    radar = _carryover_radar(
        SplitMarkerDrainSerial([b'noise{"sample_', b'time":946.0}\r\n{"I":[1]}'])
    )

    assert radar.rearm_rolling_buffer(16) is False
    assert radar.rearm_carryover == b'{"sample_time":946.0}\r\n{"I":[1]}'
    assert radar.serial.writes == []
    assert radar.serial.resets == 0


def test_drain_timeout_with_fresh_capture_still_carries_over():
    """Budget exhausted mid-dump: the head read so far still beats discarding."""
    radar = _carryover_radar(StreamingCaptureSerial())
    radar.REARM_DRAIN_TIMEOUT_S = 0.6  # instance shadow keeps the test fast

    assert radar.rearm_rolling_buffer(16) is False
    assert radar.rearm_carryover.startswith(b'{"sample_time"')
    assert radar.rolling_buffer_rearm_pending is True
    # Capture found: the write phase is skipped even though the drain timed out.
    assert radar.serial.writes == []
    assert radar.serial.resets == 0


def test_idle_board_rearm_leaves_no_carryover():
    """No fresh capture anywhere: the normal re-arm is untouched."""
    serial = TimeoutWriteSerial(fail_writes=False)
    radar = _carryover_radar(serial)

    assert radar.rearm_rolling_buffer(16) is True
    assert radar.rearm_carryover is None
    assert radar.rolling_buffer_rearm_pending is False
    assert any(b"PA" in w for w in serial.writes)


def test_window_noise_without_a_marker_is_reset_as_before():
    """Unsolicited bytes in the write window are not a capture: normal flow."""

    class WindowNoiseSerial(CaptureInWindowSerial):
        def __init__(self):
            super().__init__(b"")
            self._noise = b'\n{"Clock":1786805707}\r\n'

        @property
        def in_waiting(self):
            return len(self._noise) if self._window_open else 0

        def read(self, _n):
            out = self._noise
            self._noise = b""
            return out

    radar = _carryover_radar(WindowNoiseSerial())

    assert radar.rearm_rolling_buffer(16) is True
    assert radar.rearm_carryover is None
    assert radar.serial.resets == 1
