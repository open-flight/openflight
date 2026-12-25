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


def test_window_noise_without_a_marker_leaves_the_normal_flow():
    """Unsolicited bytes in the write window are not a capture: the re-arm
    completes normally. No reset runs — the live path never calls
    reset_input_buffer (it races incoming data); the window scan drained
    the noise and the next wait's pending scan would handle any leftovers."""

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
    assert radar.serial.resets == 0


class SplitMarkerWindowSerial:
    """Quiet during the drain; the window opens with a dump whose capture
    marker is split across two reads — a single read sees only a prefix."""

    def __init__(self, chunks):
        self.is_open = True
        self.writes = []
        self.resets = 0
        self._chunks = list(chunks)
        self._window_open = False

    @property
    def in_waiting(self):
        return len(self._chunks[0]) if (self._window_open and self._chunks) else 0

    def read(self, n):
        if not self._window_open or not self._chunks:
            return b""
        return self._chunks.pop(0)[:n]

    def reset_input_buffer(self):
        self.resets += 1

    def write(self, data):
        self.writes.append(data)
        if len(self.writes) >= 3:
            self._window_open = True

    def flush(self):
        pass


def test_window_marker_split_across_reads_is_detected():
    """A marker straddling two window reads must be recognized, not reset
    away: one read would see a bare prefix and discard it with the reset."""
    serial = SplitMarkerWindowSerial([b'{"sample_', b'time":946.0}\r\n{"I":[1]}'])
    radar = _carryover_radar(serial)

    assert radar.rearm_rolling_buffer(16) is False
    assert radar.rearm_carryover == b'{"sample_time":946.0}\r\n{"I":[1]}'
    assert radar.rolling_buffer_rearm_pending is True
    assert serial.resets == 0


class HandoffCaptureSerial:
    """Quiet through the whole re-arm; a fresh dump lands during the
    handoff (after the re-arm returned, before the next wait starts)."""

    def __init__(self, dump: bytes):
        self.is_open = True
        self.writes = []
        self.resets = 0
        self._dump = dump
        self._released = False

    @property
    def in_waiting(self):
        return len(self._dump) if self._released else 0

    def read(self, _n):
        out = self._dump
        self._dump = b""
        return out

    def reset_input_buffer(self):
        self.resets += 1
        if self._released:
            self._dump = b""

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        pass


def test_swing_during_rearm_to_wait_handoff_is_delivered():
    """A swing between the re-arm and the next wait must not be reset away:
    the wait's pending-bytes scan stashes it as carryover and delivers it."""
    dump = _DUMP_HEAD + b'{"Q":[1,2,3]}\r\n'
    serial = HandoffCaptureSerial(dump)
    radar = _carryover_radar(serial)

    # Phase 1: clean re-arm — the dump has not been released yet.
    assert radar.rearm_rolling_buffer(16) is True
    assert radar.rearm_carryover is None
    assert serial.resets == 0  # the live path runs no reset at all

    # Phase 2: the swing lands during the handoff — bytes are in the buffer
    # before the next wait starts.
    serial._released = True
    response = radar.wait_for_hardware_trigger(timeout=1.0, discard_pending_input=True)

    assert response == dump.decode("ascii")  # the complete capture, not a markerless tail
    assert serial.resets == 0  # the wait did NOT reset the pending capture


class LateTailSerial:
    """Quiet at the handoff; the dump tail lands a short while later."""

    def __init__(self, tail: bytes, delay_s: float = 0.1):
        self.is_open = True
        self._tail = tail
        self._ready_at = time.monotonic() + delay_s
        self.resets = 0

    @property
    def in_waiting(self):
        return len(self._tail) if time.monotonic() >= self._ready_at else 0

    def read(self, _n):
        out = self._tail
        self._tail = b""
        return out

    def reset_input_buffer(self):
        self.resets += 1

    def write(self, data):
        pass

    def flush(self):
        pass


def test_partial_carryover_waits_for_the_tail():
    """The carryover idle timer starts at the handoff, not at the stash:
    a partial carryover (Q array still open) must not be returned early
    just because the stash happened seconds ago."""
    partial = _DUMP_HEAD + b'{"Q":[1,2'
    tail = b",3]}\r\n"
    radar = _carryover_radar(LateTailSerial(tail))
    # Stashed seconds ago — the old code counted that whole span as idle
    # and broke out of the wait on the first quiet iteration.
    radar._rearm_carryover = partial
    radar._rearm_carryover_first_byte = time.time() - 5.0

    response = radar.wait_for_hardware_trigger(timeout=2.0, discard_pending_input=True)

    assert response == (partial + tail).decode("ascii")
    assert radar.serial.resets == 0


# --- Scan-boundary fragments ------------------------------------------------
#
# A capture that begins while a bounded scan runs can split across the scan
# boundary: the marker prefix is scanned and discarded, the tail lands after
# the scan went quiet. The wait then recognizes the tail (trigger_time) but
# the parser rejects it without the sample_time head. The scan must carry
# its unmatched marker-prefix suffix into the read stream instead.


_SPLIT_PREFIX = b'{"sample_'
_SPLIT_TAIL = b'time":946.0}\r\n{"I":[1]}\r\n{"Q":[1,2,3]}\r\n'


class SplitCaptureScanSerial:
    """A marker prefix is pending when the wait starts; the rest of the
    capture lands after the wait's pending scan went quiet."""

    def __init__(self, prefix: bytes, tail: bytes, tail_delay_s: float = 0.2):
        self.is_open = True
        self.writes = []
        self.resets = 0
        self._prefix = prefix
        self._tail = tail
        self._tail_ready_at = time.monotonic() + tail_delay_s

    @property
    def in_waiting(self):
        if self._prefix:
            return len(self._prefix)
        if time.monotonic() >= self._tail_ready_at:
            return len(self._tail)
        return 0

    def read(self, _n):
        if self._prefix:
            out = self._prefix
            self._prefix = b""
            return out
        if time.monotonic() >= self._tail_ready_at:
            out = self._tail
            self._tail = b""
            return out
        return b""

    def reset_input_buffer(self):
        self.resets += 1
        self._prefix = b""
        self._tail = b""

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        pass


def test_capture_split_across_wait_scan_is_carried_into_the_read_stream():
    """A capture that begins while the wait's pending scan runs must not be
    orphaned: the scan ends on the bare marker prefix, the wait carries the
    fragment into its read stream, and the tail that lands later completes
    the capture (the old code discarded the prefix and the parser rejected
    the markerless-tail response)."""
    serial = SplitCaptureScanSerial(_SPLIT_PREFIX, _SPLIT_TAIL)
    radar = _carryover_radar(serial)

    response = radar.wait_for_hardware_trigger(timeout=2.0, discard_pending_input=True)

    assert response == (_SPLIT_PREFIX + _SPLIT_TAIL).decode("ascii")
    assert serial.resets == 0  # the split capture was carried, not flushed


class WindowFragmentSerial:
    """Quiet drain; the write window opens with a bare marker prefix; the
    capture tail lands a short while later."""

    def __init__(self, prefix: bytes, tail: bytes, tail_delay_s: float = 1.0):
        self.is_open = True
        self.writes = []
        self.resets = 0
        self._prefix = prefix
        self._tail = tail
        self._window_open = False
        self._tail_ready_at = time.monotonic() + tail_delay_s

    @property
    def in_waiting(self):
        if self._prefix and self._window_open:
            return len(self._prefix)
        if time.monotonic() >= self._tail_ready_at:
            return len(self._tail)
        return 0

    def read(self, _n):
        if self._prefix and self._window_open:
            out = self._prefix
            self._prefix = b""
            return out
        if time.monotonic() >= self._tail_ready_at:
            out = self._tail
            self._tail = b""
            return out
        return b""

    def reset_input_buffer(self):
        self.resets += 1
        if self._window_open:
            self._prefix = b""
            self._tail = b""

    def write(self, data):
        self.writes.append(data)
        if len(self.writes) >= 3:
            self._window_open = True

    def flush(self):
        pass


def test_window_fragment_is_carried_to_the_next_wait():
    """A capture that began during the re-arm window and split across the
    scan: the fragment is carried to the next wait (no reset — the tail is
    still streaming) and the complete capture is delivered."""
    serial = WindowFragmentSerial(_SPLIT_PREFIX, _SPLIT_TAIL)
    radar = _carryover_radar(serial)

    # The re-arm itself worked: the board is armed, the fragment is not a
    # capture head, and nothing may be flushed while the tail streams in.
    assert radar.rearm_rolling_buffer(16) is True
    assert radar.rearm_carryover is None
    assert radar._rearm_scan_fragment == _SPLIT_PREFIX  # pylint: disable=protected-access
    assert serial.resets == 0

    response = radar.wait_for_hardware_trigger(timeout=2.0, discard_pending_input=True)

    assert response == (_SPLIT_PREFIX + _SPLIT_TAIL).decode("ascii")
    assert serial.resets == 0


class ConstantTrickleSerial:
    """One noise byte is always available: a scan never goes quiet and the
    buffer is never empty at the reset decision."""

    def __init__(self):
        self.is_open = True
        self.writes = []
        self.resets = 0

    @property
    def in_waiting(self):
        return 1

    def read(self, _n):
        return b"."

    def reset_input_buffer(self):
        self.resets += 1

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        pass


def test_rearm_reset_is_skipped_when_bytes_land_after_the_scan():
    """The live path runs no reset at all (reset_input_buffer races incoming
    data); this pins that the re-arm never flushes bytes that landed after
    the window scan — a capture starting in the gap would be lost."""
    radar = _carryover_radar(ConstantTrickleSerial())
    radar.REARM_DRAIN_TIMEOUT_S = 0.6  # instance shadow keeps the test fast

    assert radar.rearm_rolling_buffer(16) is True
    assert radar.serial.resets == 0  # no flush, buffer or not
    assert radar.rearm_carryover is None


def test_wait_reset_is_skipped_when_bytes_land_after_the_pending_scan():
    """The same guarantee on the wait side: pending bytes are kept for the
    read loop instead of being flushed by a reset that races them."""
    radar = _carryover_radar(ConstantTrickleSerial())

    response = radar.wait_for_hardware_trigger(timeout=0.4, discard_pending_input=True)

    assert response == ""  # noise only: no capture, no crash
    assert radar.serial.resets == 0


class PostScanCaptureSerial:
    """Noise is pending when the wait starts; the capture head lands after
    the pending scan finished — in the gap where the old code would have
    run its reset."""

    def __init__(self, noise: bytes, capture: bytes, delay_s: float = 0.15):
        self.is_open = True
        self.writes = []
        self.resets = 0
        self._noise = noise
        self._capture = capture
        self._capture_ready_at = time.monotonic() + delay_s

    @property
    def in_waiting(self):
        if self._noise:
            return len(self._noise)
        if time.monotonic() >= self._capture_ready_at:
            return len(self._capture)
        return 0

    def read(self, _n):
        if self._noise:
            out = self._noise
            self._noise = b""
            return out
        if time.monotonic() >= self._capture_ready_at:
            out = self._capture
            self._capture = b""
            return out
        return b""

    def reset_input_buffer(self):
        self.resets += 1
        self._noise = b""
        self._capture = b""

    def write(self, data):
        self.writes.append(data)

    def flush(self):
        pass


def test_capture_arriving_after_the_pending_scan_is_delivered_not_flushed():
    """A capture that lands after the wait's pending scan must survive: the
    live path runs no reset (reset_input_buffer races incoming data — a head
    arriving between an in_waiting check and the flush would be lost, and no
    later scan recovers discarded bytes), so the read loop picks the capture
    up like any mid-wait arrival."""
    capture = _DUMP_HEAD + b'{"Q":[1,2,3]}\r\n'
    serial = PostScanCaptureSerial(b"\nnoise\r\n", capture)
    radar = _carryover_radar(serial)

    response = radar.wait_for_hardware_trigger(timeout=2.0, discard_pending_input=True)

    assert response == capture.decode("ascii")
    assert serial.resets == 0
