"""Background filtering and pre-impact snapshot selection for an inclinometer."""

from __future__ import annotations

import logging
import math
import statistics
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
from typing import Callable, Protocol

from .models import (
    AccelerationSample,
    OrientationSnapshot,
    SnapshotSelection,
    SteadyOrientation,
    gravity_roll_deg,
    median_standard_error,
)

logger = logging.getLogger(__name__)

# A shot takes a reading this old, or one the swing shook, only when the first quiet
# reading taken wholly after impact agrees with it in pitch and roll; it waits at most
# CONFIRM_WAIT_S for that reading.
MAX_CONFIRMED_AGE_S = 60.0
# The confirming window's own scatter, at most: a window still carrying the shake's last
# samples passes the stability gate but its median can sit half a degree off.
CONFIRM_MAX_STD_DEG = 0.15
# A move is a change beyond this, or beyond three standard errors of the two windows'
# medians (1.2533 std / sqrt(n) each), whichever is larger: never a still unit's noise.
MOVE_TOLERANCE_DEG = 0.3
CONFIRM_WAIT_S = 1.0
UNIT_MOVED = "the unit moved"

# The steady average: the mean gravity of the samples kept while the unit stood still, up
# to STEADY_WINDOW_S back from an impact. A sample is kept only when every window that
# held it was stationary. Going back from the impact a chunk at a time (as many samples
# as are already kept, between one second and STEADY_CHUNK_S of them, never across a
# shaken stretch), a chunk is kept while its pitch and roll agree with the newest
# STEADY_ANCHOR_S kept: within STEADY_TOLERANCE_DEG, or STEADY_TOLERANCE_SIGMAS standard
# errors of the difference if that is more. The first chunk that disagrees ends it: the
# unit moved or drifted there. Then the newest second kept, the newest two, four and so
# on are each put against all the older readings kept: where they disagree the newest
# alone are the average (a move with no shake shows soonest this way).
#
# A hard shake (a window scattering over STEADY_SHAKE_FACTOR times the stability limit, or
# off one g) or STEADY_UNWATCHED_S without a sample may have been the unit being moved,
# and a few seconds of readings cannot show a move of a few tenths of a degree. Nothing
# older is kept until STEADY_ANCHOR_S of readings since agree, all together, with the
# STEADY_ANCHOR_S before it.
STEADY_WINDOW_S = 300.0
STEADY_CHUNK_S = 10.0
STEADY_ANCHOR_S = 30.0
STEADY_TOLERANCE_DEG = 0.1
STEADY_TOLERANCE_SIGMAS = 4.0
STEADY_SHAKE_FACTOR = 2.0
STEADY_UNWATCHED_S = 1.0
# A hard shake this close before the impact is the swing's: nothing can be kept that late,
# and the selection's own rule answers for a unit the swing moved. An earlier one with
# nothing kept since leaves no average at all.
STEADY_SWING_S = 2.0
# consecutive kept samples further apart than this many sample periods are a gap
STEADY_GAP_PERIODS = 2.5
STEADY_DISAGREES_WITH_SHOT = "the steady average disagrees with this shot's own reading"


def _together(kept: list[_GravitySum]) -> _GravitySum:
    """A kept stretch (oldest first) as one sum."""
    whole = kept[-1]
    for item in reversed(kept[:-1]):
        whole = whole.with_older(item)
    return whole


def _kept_stretch(
    seconds: list[_GravitySum], sample_hz: float, pitch_noise_deg: float, roll_noise_deg: float
) -> tuple[int, str | None]:
    """Where the stretch kept for an impact starts in ``seconds`` (oldest first, never
    empty), and why it reaches no further back: ``readings_disagree``, ``possible_move``,
    or None when the readings ran out. See the STEADY_ constants for the rule."""
    second_samples = max(1, round(sample_hz))
    chunk_samples = round(STEADY_CHUNK_S * sample_hz)
    anchor_samples = round(STEADY_ANCHOR_S * sample_hz)
    total: _GravitySum | None = None
    anchor: _GravitySum | None = None
    kept_from = len(seconds)
    index = len(seconds) - 1
    while index >= 0:
        wanted = min(max(total.count if total else 0, second_samples), chunk_samples)
        chunk = seconds[index]
        index -= 1
        while index >= 0 and chunk.count < wanted and not chunk.after_break:
            chunk = chunk.with_older(seconds[index])
            index -= 1
        if anchor is not None and _stretches_disagree(
            chunk, anchor, pitch_noise_deg, roll_noise_deg
        ):
            return kept_from, "readings_disagree"
        total = chunk if total is None else total.with_older(chunk)
        kept_from = index + 1
        if anchor is None or anchor.count < anchor_samples:
            anchor = total
        if chunk.after_possible_move and index >= 0:
            if total.count < anchor_samples:
                return kept_from, "possible_move"
            # all the readings since, against the half minute before it
            before_it = seconds[index]
            older = index - 1
            while (
                older >= 0
                and before_it.count < anchor_samples
                and not before_it.after_possible_move
            ):
                before_it = before_it.with_older(seconds[older])
                older -= 1
            if _stretches_disagree(before_it, total, pitch_noise_deg, roll_noise_deg):
                return kept_from, "readings_disagree"
    return kept_from, None


def _newest_that_disagree(
    kept: list[_GravitySum], first_samples: int, pitch_noise_deg: float, roll_noise_deg: float
) -> _GravitySum | None:
    """The newest of a kept stretch (oldest first) where they disagree with all its older
    readings: the newest ``first_samples``, then twice as many and so on. None when no
    such split disagrees."""
    whole = _together(kept)
    wanted = first_samples
    newest: _GravitySum | None = None
    position = len(kept) - 1
    while True:
        while position >= 0 and (newest is None or newest.count < wanted):
            newest = kept[position] if newest is None else newest.with_older(kept[position])
            position -= 1
        if position < 0:
            return None
        if _stretches_disagree(
            newest, whole.without_newest(newest), pitch_noise_deg, roll_noise_deg
        ):
            return newest
        wanted *= 2


class Accelerometer(Protocol):  # pylint: disable=unnecessary-ellipsis
    """Sensor contract required by the service."""

    def initialize(self) -> None:
        """Configure and verify the sensor."""
        ...  # pylint: disable=unnecessary-ellipsis

    def read(self, *, timestamp: float | None = None) -> AccelerationSample:
        """Read one acceleration sample."""
        ...  # pylint: disable=unnecessary-ellipsis

    def close(self) -> None:
        """Release sensor resources."""
        ...  # pylint: disable=unnecessary-ellipsis


def pitch_degrees(sample: AccelerationSample) -> float:
    """Return enclosure pitch; positive Y is positive tilt-back."""
    return math.degrees(math.atan2(sample.y_g, math.hypot(sample.x_g, sample.z_g)))


def move_tolerance_deg(std_a: float, count_a: int, std_b: float, count_b: int) -> float:
    """How far two windows' medians may differ on a still unit."""
    error = math.hypot(median_standard_error(std_a, count_a), median_standard_error(std_b, count_b))
    return max(MOVE_TOLERANCE_DEG, 3.0 * error)


@dataclass
class _GravitySum:  # pylint: disable=too-many-instance-attributes
    """Kept samples summed: about a second of them, or a chunk or a stretch of those."""

    start: float
    end: float
    # the first kept sample after a shaken stretch or a gap in the readings
    after_break: bool = False
    # that stretch was a hard shake, or the sensor went unread: the unit may have moved
    after_possible_move: bool = False
    count: int = 0
    x_g: float = 0.0
    y_g: float = 0.0
    z_g: float = 0.0
    pitch: float = 0.0
    roll: float = 0.0
    # the samples' scatter about their own second's mean, as sums of squares (a move or a
    # drift between seconds does not enter it), and its degrees of freedom
    pitch_scatter: float = 0.0
    roll_scatter: float = 0.0
    scatter_freedom: int = 0

    def add(self, sample: AccelerationSample) -> None:
        """Add one sample to a second's sum (before it is merged into anything)."""
        pitch = pitch_degrees(sample)
        roll = gravity_roll_deg(sample.x_g, sample.y_g, sample.z_g)
        if self.count:
            # Welford's update of the sum of squares about the running mean
            weight = self.count / (self.count + 1)
            self.pitch_scatter += (pitch - self.pitch / self.count) ** 2 * weight
            self.roll_scatter += (roll - self.roll / self.count) ** 2 * weight
            self.scatter_freedom += 1
        self.end = sample.timestamp
        self.count += 1
        self.x_g += sample.x_g
        self.y_g += sample.y_g
        self.z_g += sample.z_g
        self.pitch += pitch
        self.roll += roll

    def with_older(self, older: "_GravitySum") -> "_GravitySum":
        """This sum and an older one together."""
        return _GravitySum(
            start=older.start,
            end=self.end,
            after_break=older.after_break,
            after_possible_move=older.after_possible_move,
            count=self.count + older.count,
            x_g=self.x_g + older.x_g,
            y_g=self.y_g + older.y_g,
            z_g=self.z_g + older.z_g,
            pitch=self.pitch + older.pitch,
            roll=self.roll + older.roll,
            pitch_scatter=self.pitch_scatter + older.pitch_scatter,
            roll_scatter=self.roll_scatter + older.roll_scatter,
            scatter_freedom=self.scatter_freedom + older.scatter_freedom,
        )

    def without_newest(self, newest: "_GravitySum") -> "_GravitySum":
        """This stretch less its newest part: the count and the pitch and roll sums only."""
        return _GravitySum(
            start=self.start,
            end=newest.start,
            count=self.count - newest.count,
            pitch=self.pitch - newest.pitch,
            roll=self.roll - newest.roll,
        )

    @property
    def pitch_deg(self) -> float:
        """The kept samples' mean pitch."""
        return self.pitch / self.count

    @property
    def roll_deg(self) -> float:
        """The kept samples' mean roll."""
        return self.roll / self.count


def _steady_tolerance_deg(noise_deg: float, count_a: int, count_b: int) -> float:
    """How far two kept stretches' means may differ on a still unit."""
    error = noise_deg * math.hypot(1.0 / math.sqrt(count_a), 1.0 / math.sqrt(count_b))
    return max(STEADY_TOLERANCE_DEG, STEADY_TOLERANCE_SIGMAS * error)


def _stretches_disagree(
    one: _GravitySum, other: _GravitySum, pitch_noise_deg: float, roll_noise_deg: float
) -> bool:
    """Whether two kept stretches differ by more than a still unit's noise, in pitch or roll."""
    return abs(one.pitch_deg - other.pitch_deg) > _steady_tolerance_deg(
        pitch_noise_deg, one.count, other.count
    ) or abs(one.roll_deg - other.roll_deg) > _steady_tolerance_deg(
        roll_noise_deg, one.count, other.count
    )


class InclinometerService:
    """Sample, filter, and retain stable enclosure orientations."""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        sensor: Accelerometer,
        *,
        zero_offset_deg: float = 0.0,
        sample_hz: float = 10.0,
        window_samples: int = 8,
        history_seconds: float = 15.0,
        max_snapshot_age_s: float = 2.0,
        max_pitch_std_deg: float = 0.5,
        gravity_range_g: tuple[float, float] = (0.85, 1.15),
        max_roll_std_deg: float = 0.5,
        steady_seconds: float = STEADY_WINDOW_S,
    ):
        if sample_hz <= 0 or window_samples < 2:
            raise ValueError("sample_hz must be positive and window_samples must be at least 2")
        self.sensor = sensor
        self.zero_offset_deg = zero_offset_deg
        self.sample_hz = sample_hz
        self.window_samples = window_samples
        self.max_snapshot_age_s = max_snapshot_age_s
        self.max_pitch_std_deg = max_pitch_std_deg
        self.max_roll_std_deg = max_roll_std_deg
        self.gravity_range_g = gravity_range_g
        self._samples: deque[AccelerationSample] = deque(maxlen=window_samples)
        history_size = max(window_samples, math.ceil(history_seconds * sample_hz))
        self._history: deque[OrientationSnapshot] = deque(maxlen=history_size)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_error: str | None = None
        self._last_error_timestamp: float | None = None
        self._last_unstable_timestamp: float | None = None
        # every unsteady window's (or failed read's) time, as far back as a shot looks
        self._unsteady: deque[float] = deque(
            maxlen=math.ceil((MAX_CONFIRMED_AGE_S + history_seconds) * sample_hz)
        )
        # the steady average's kept samples, about a second to a sum; 0 seconds keeps none
        self.steady_seconds = steady_seconds
        self._kept: deque[_GravitySum] = deque()
        self._sample_index = -1
        self._last_unstable_index = -1
        self._last_possible_move_index = -1
        self._possible_move_times: deque[float] = deque(maxlen=self._unsteady.maxlen)
        self._last_kept_index = -1

    def start(self) -> None:
        """Initialize hardware and start the sampling thread."""
        self.sensor.initialize()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._sample_loop,
            name="openflight-inclinometer",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop sampling and release the I2C bus."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.sensor.close()

    def _sample_loop(self) -> None:
        interval_s = 1.0 / self.sample_hz
        while not self._stop_event.is_set():
            started = time.monotonic()
            try:
                self.add_sample(self.sensor.read())
                with self._lock:
                    self._last_error = None
                    self._last_error_timestamp = None
            except Exception as error:  # pylint: disable=broad-exception-caught
                with self._lock:
                    self._last_error = str(error)
                    self._last_error_timestamp = time.time()
                    self._unsteady.append(self._last_error_timestamp)
                logger.warning("LIS3DH sample failed: %s", error)
            delay = max(0.0, interval_s - (time.monotonic() - started))
            self._stop_event.wait(delay)

    def add_sample(self, sample: AccelerationSample) -> OrientationSnapshot | None:
        """Add one sample and return a snapshot when the window is stationary."""
        with self._lock:
            self._sample_index += 1
            if (
                self._samples
                and sample.timestamp - self._samples[-1].timestamp > STEADY_UNWATCHED_S
            ):
                self._note_possible_move(sample.timestamp)
            if len(self._samples) == self.window_samples:
                # every window that held the leaving sample has now been judged
                self._keep_if_steady(self._samples[0], self._sample_index - self.window_samples)
            self._samples.append(sample)
            if len(self._samples) < self.window_samples:
                return None
            samples = list(self._samples)
            pitches = [pitch_degrees(item) for item in samples]
            pitch_std = statistics.pstdev(pitches)
            roll_std = statistics.pstdev(
                gravity_roll_deg(item.x_g, item.y_g, item.z_g) for item in samples
            )
            x_g = statistics.median(item.x_g for item in samples)
            y_g = statistics.median(item.y_g for item in samples)
            z_g = statistics.median(item.z_g for item in samples)
            gravity_g = math.sqrt(x_g * x_g + y_g * y_g + z_g * z_g)
            off_one_g = not self.gravity_range_g[0] <= gravity_g <= self.gravity_range_g[1]
            if off_one_g or pitch_std > self.max_pitch_std_deg or roll_std > self.max_roll_std_deg:
                self._last_unstable_timestamp = sample.timestamp
                self._last_unstable_index = self._sample_index
                if (
                    off_one_g
                    or pitch_std > STEADY_SHAKE_FACTOR * self.max_pitch_std_deg
                    or roll_std > STEADY_SHAKE_FACTOR * self.max_roll_std_deg
                ):
                    self._note_possible_move(sample.timestamp)
                self._unsteady.append(sample.timestamp)
                return None
            raw_pitch = statistics.median(pitches)
            snapshot = OrientationSnapshot(
                timestamp=sample.timestamp,
                x_g=x_g,
                y_g=y_g,
                z_g=z_g,
                gravity_g=gravity_g,
                raw_pitch_deg=raw_pitch,
                calibrated_pitch_deg=raw_pitch + self.zero_offset_deg,
                pitch_std_deg=pitch_std,
                sample_count=len(samples),
                window_start_timestamp=samples[0].timestamp,
                roll_std_deg=roll_std,
            )
            self._history.append(snapshot)
            return snapshot

    def _note_possible_move(self, timestamp: float) -> None:
        """A hard shake, or the first sample after the sensor went unread (lock held)."""
        self._last_possible_move_index = self._sample_index
        self._possible_move_times.append(timestamp)

    def _keep_if_steady(self, sample: AccelerationSample, index: int) -> None:
        """Keep a sample for the steady average when no window that held it was unsteady.

        Called with the lock held, as the sample leaves the window.
        """
        if self.steady_seconds <= 0 or self._last_unstable_index >= index:
            return
        last = self._kept[-1] if self._kept else None
        broken = last is not None and (
            index != self._last_kept_index + 1
            or sample.timestamp - last.end > STEADY_GAP_PERIODS / self.sample_hz
        )
        if last is None or broken or last.count >= max(1, round(self.sample_hz)):
            last = _GravitySum(
                start=sample.timestamp,
                end=sample.timestamp,
                after_break=broken,
                after_possible_move=broken
                and self._last_possible_move_index > self._last_kept_index,
            )
            self._kept.append(last)
        last.add(sample)
        self._last_kept_index = index
        # impacts are asked about a little late: keep that much more than the window
        oldest = sample.timestamp - self.steady_seconds - MAX_CONFIRMED_AGE_S
        while self._kept[0].end < oldest:
            self._kept.popleft()

    def steady_for_impact(self, impact_timestamp: float) -> SteadyOrientation | None:
        """The unit's mean gravity over the stretch it stood still up to an impact.

        See the STEADY_ constants for the rule. None with fewer kept samples than a window,
        or with nothing kept since the unit may have been moved.
        """
        if self.steady_seconds <= 0:
            return None
        earliest = impact_timestamp - self.steady_seconds
        with self._lock:
            before = [replace(item) for item in self._kept if item.end <= impact_timestamp]
            possible_moves = list(self._possible_move_times)
        seconds = [item for item in before if item.start >= earliest]
        freedom = sum(item.scatter_freedom for item in seconds)
        if not freedom:
            return None
        if any(seconds[-1].end < at <= impact_timestamp - STEADY_SWING_S for at in possible_moves):
            return None
        # one sample's scatter, from within the seconds: the sensor's noise, whatever the
        # unit did between them
        pitch_noise = math.sqrt(sum(item.pitch_scatter for item in seconds) / freedom)
        roll_noise = math.sqrt(sum(item.roll_scatter for item in seconds) / freedom)
        kept_from, ended_by = _kept_stretch(seconds, self.sample_hz, pitch_noise, roll_noise)
        if ended_by is None:
            ended_by = "five_minute_limit" if len(seconds) < len(before) else "first_reading"
        kept = seconds[kept_from:]
        total = _newest_that_disagree(kept, max(1, round(self.sample_hz)), pitch_noise, roll_noise)
        if total is not None:
            ended_by = "readings_disagree"
        else:
            total = _together(kept)
        if total.count < self.window_samples:
            return None
        x_g, y_g, z_g = (total.x_g / total.count, total.y_g / total.count, total.z_g / total.count)
        raw_pitch = math.degrees(math.atan2(y_g, math.hypot(x_g, z_g)))
        reading = OrientationSnapshot(
            timestamp=total.end,
            x_g=x_g,
            y_g=y_g,
            z_g=z_g,
            gravity_g=math.sqrt(x_g * x_g + y_g * y_g + z_g * z_g),
            raw_pitch_deg=raw_pitch,
            calibrated_pitch_deg=raw_pitch + self.zero_offset_deg,
            pitch_std_deg=pitch_noise,
            sample_count=total.count,
            window_start_timestamp=total.start,
            roll_std_deg=roll_noise,
        )
        return SteadyOrientation(
            reading=reading,
            pitch_sigma_deg=pitch_noise / math.sqrt(total.count),
            roll_sigma_deg=roll_noise / math.sqrt(total.count),
            span_s=total.end - total.start,
            ended_by=ended_by,
        )

    def _with_steady(
        self, selection: SnapshotSelection, impact_timestamp: float
    ) -> SnapshotSelection:
        """A shot's chosen reading with the steady average, when the two agree."""
        steady = self.steady_for_impact(impact_timestamp)
        snapshot = selection.snapshot
        if steady is None or snapshot is None:
            return selection
        pitch_tolerance = max(
            MOVE_TOLERANCE_DEG,
            3.0 * math.hypot(selection.pitch_reading_sigma_deg, steady.pitch_sigma_deg),
        )
        roll_tolerance = max(
            MOVE_TOLERANCE_DEG,
            3.0 * math.hypot(selection.roll_reading_sigma_deg, steady.roll_sigma_deg),
        )
        if (
            abs(steady.reading.calibrated_pitch_deg - snapshot.calibrated_pitch_deg)
            > pitch_tolerance
            or abs(steady.reading.roll_deg - snapshot.roll_deg) > roll_tolerance
        ):
            return replace(selection, steady_not_applied=STEADY_DISAGREES_WITH_SHOT)
        return replace(selection, steady=steady)

    def snapshot_for_impact(self, impact_timestamp: float) -> SnapshotSelection:
        """Select the newest stable snapshot at or before an impact."""
        with self._lock:
            candidates = [item for item in self._history if item.timestamp <= impact_timestamp]
            last_error = self._last_error
            error_timestamp = self._last_error_timestamp
            unstable_timestamp = self._last_unstable_timestamp
        if not candidates:
            status = "sensor_error" if last_error else "no_stable_preimpact_reading"
            return SnapshotSelection(snapshot=None, status=status)
        snapshot = candidates[-1]
        age_s = max(0.0, impact_timestamp - snapshot.timestamp)
        if error_timestamp is not None and snapshot.timestamp < error_timestamp <= impact_timestamp:
            return SnapshotSelection(snapshot=None, status="sensor_error", age_s=age_s)
        if (
            unstable_timestamp is not None
            and snapshot.timestamp < unstable_timestamp <= impact_timestamp
        ):
            return SnapshotSelection(snapshot=None, status="moving", age_s=age_s)
        if age_s > self.max_snapshot_age_s:
            return SnapshotSelection(snapshot=None, status="stale", age_s=age_s)
        return SnapshotSelection(snapshot=snapshot, status="stable", age_s=age_s)

    def snapshot_for_shot(
        self,
        impact_timestamp: float,
        *,
        wait_s: float = CONFIRM_WAIT_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> SnapshotSelection:
        """The reading a shot is corrected with, and the rule that chose it.

        ``recent_stable``: the newest stable reading within ``max_snapshot_age_s`` of impact.
        Else a reading up to ``MAX_CONFIRMED_AGE_S`` old stands once the first quiet reading
        after impact agrees with it (``confirmed_after_impact``); a unit that moved gets none.
        A chosen reading comes with the unit's steady average (``steady``) when they agree.
        """
        with self._lock:
            candidates = [item for item in self._history if item.timestamp <= impact_timestamp]
            last_error = self._last_error
        if not candidates:
            status = "sensor_error" if last_error else "no_stable_preimpact_reading"
            return SnapshotSelection(snapshot=None, status=status)
        snapshot = candidates[-1]
        age_s = max(0.0, impact_timestamp - snapshot.timestamp)
        if age_s > MAX_CONFIRMED_AGE_S:
            return SnapshotSelection(
                snapshot=None,
                status="stale",
                age_s=age_s,
                reason=f"the last steady reading is over {MAX_CONFIRMED_AGE_S:g} s old",
            )
        with self._lock:
            disturbed = any(snapshot.timestamp < at <= impact_timestamp for at in self._unsteady)
        if age_s <= self.max_snapshot_age_s and not disturbed:
            return self._with_steady(
                SnapshotSelection(snapshot, "stable", age_s, rule="recent_stable"),
                impact_timestamp,
            )
        after = self._first_stable_after(impact_timestamp, wait_s, sleep)
        if after is None:
            return SnapshotSelection(
                snapshot=None,
                status="unconfirmed",
                age_s=age_s,
                reason="no steady reading after impact shows the unit did not move",
            )
        pitch_change = after.calibrated_pitch_deg - snapshot.calibrated_pitch_deg
        roll_change = after.roll_deg - snapshot.roll_deg
        pitch_tolerance = move_tolerance_deg(
            snapshot.pitch_std_deg, snapshot.sample_count, after.pitch_std_deg, after.sample_count
        )
        roll_tolerance = move_tolerance_deg(
            snapshot.roll_std_deg, snapshot.sample_count, after.roll_std_deg, after.sample_count
        )
        confirmation = {
            "timestamp": after.timestamp,
            "pitch_change_deg": round(pitch_change, 3),
            "roll_change_deg": round(roll_change, 3),
            "pitch_tolerance_deg": round(pitch_tolerance, 3),
            "roll_tolerance_deg": round(roll_tolerance, 3),
        }
        if abs(pitch_change) > pitch_tolerance or abs(roll_change) > roll_tolerance:
            return SnapshotSelection(
                snapshot=None,
                status="moved",
                age_s=age_s,
                reason=UNIT_MOVED,
                confirmation=confirmation,
            )
        return self._with_steady(
            SnapshotSelection(
                snapshot, "stable", age_s, rule="confirmed_after_impact", confirmation=confirmation
            ),
            impact_timestamp,
        )

    def _first_stable_after(
        self, impact_timestamp: float, wait_s: float, sleep: Callable[[float], None]
    ) -> OrientationSnapshot | None:
        """The first quiet reading whose window starts after impact; waits up to ``wait_s``."""
        deadline = time.monotonic() + max(0.0, wait_s)
        while True:
            with self._lock:
                found = next(
                    (
                        item
                        for item in self._history
                        if item.window_start > impact_timestamp
                        and item.pitch_std_deg <= CONFIRM_MAX_STD_DEG
                        and item.roll_std_deg <= CONFIRM_MAX_STD_DEG
                    ),
                    None,
                )
            if found is not None or time.monotonic() >= deadline:
                return found
            sleep(min(0.05, 1.0 / self.sample_hz))

    def wait_for_stable(self, timeout_s: float = 2.0) -> SnapshotSelection:
        """Wait briefly for a startup orientation diagnostic."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            selection = self.snapshot_for_impact(time.time())
            if selection.snapshot is not None:
                return selection
            time.sleep(min(0.05, 1.0 / self.sample_hz))
        return self.snapshot_for_impact(time.time())

    @property
    def last_error(self) -> str | None:
        """Most recent sensor error, cleared after the next valid read."""
        with self._lock:
            return self._last_error
