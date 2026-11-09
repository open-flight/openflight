"""Checked conditional envelopes from the sealed normal-clock package; no physical phase.

Pure functions extracted unchanged from this project's normal-slot-admitted-001
clock_evidence.py, under the repository's AGPL-3.0-or-later license.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from fractions import Fraction

MODULUS = 1 << 32
HALF = MODULUS // 2


def tick_delta(later, earlier):
    return (int(later) - int(earlier)) % (1 << 32)


def _uint(value, bits=32):
    if type(value) is not int or not 0 <= value < 1 << bits:
        raise ValueError(f"expected unsigned {bits}-bit integer")
    return value


def _hex(value, digits):
    if not isinstance(value, str) or not re.fullmatch(rf"[0-9a-f]{{{digits}}}", value):
        raise ValueError("invalid lowercase hex field")
    if digits == 16 and int(value, 16) == 0:
        raise ValueError("zero nonce")
    return value


@dataclass(frozen=True)
class ProbeReply:
    """Counter readings inside one identified CLI command; ticks are still raw."""

    build: str
    request: str
    boot: str
    seq: int
    rx_tick: int
    tx_tick: int
    tick_hz: int
    frame_seq: int


@dataclass(frozen=True)
class ProbeObservation:
    """One probe enclosed by host MONOTONIC reads on one declared connection."""

    reply: ProbeReply
    before_ns: int
    after_ns: int
    host_boot: str
    connection: str
    cli_after_ns: int | None = None

    def validate(self):
        """Require a whole causal bracket, not a callback or write-return estimate."""
        _uint(self.before_ns, 63)
        _uint(self.after_ns, 63)
        if self.cli_after_ns is not None:
            _uint(self.cli_after_ns, 63)
            if self.cli_after_ns < self.after_ns:
                raise ValueError("CLI completion precedes counter bracket")
        for value in (
            self.reply.seq,
            self.reply.rx_tick,
            self.reply.tx_tick,
            self.reply.tick_hz,
            self.reply.frame_seq,
        ):
            _uint(value)
        _hex(self.reply.request, 16)
        _hex(self.reply.boot, 16)
        _hex(self.reply.build, 64)
        if (
            self.after_ns < self.before_ns
            or self.reply.tick_hz == 0
            or not isinstance(self.host_boot, str)
            or not self.host_boot
            or not isinstance(self.connection, str)
            or not self.connection
        ):
            raise ValueError("invalid host bracket or epoch")


def _rate_bounds(bounds):
    if not isinstance(bounds, (tuple, list)) or len(bounds) != 2:
        raise ValueError("explicit oscillator rate bounds required")
    low, high = (_uint(value) for value in bounds)
    if not 0 < low <= high:
        raise ValueError("invalid rate bounds")
    return low, high


def _duration_bounds(ticks, rates):
    values = [Fraction(ticks * 1_000_000_000, rate) for rate in rates]
    return min(values), max(values)


def probe_envelope(observation, target_tick, *, target_epoch, rate_hz_bounds, max_distance_ns):
    """Map a nearby same-epoch counter conditionally, with outward integer rounding.

    max_distance_ns declares an independently justified proximity limit. It cannot
    establish a wrap count or prove that a frame belongs to this runtime epoch.
    """
    observation.validate()
    _uint(target_tick)
    _uint(max_distance_ns, 63)
    rates = _rate_bounds(rate_hz_bounds)
    probe = observation.reply
    if target_epoch != (probe.build, probe.boot):
        raise ValueError("target runtime epoch mismatch")
    if not 0 < max_distance_ns < Fraction(HALF * 1_000_000_000, rates[1]):
        raise ValueError("proximity must be shorter than fastest half-wrap")
    process_ticks = tick_delta(probe.tx_tick, probe.rx_tick)
    if process_ticks >= HALF:
        raise ValueError("counter reversed or ambiguous during exchange")
    if _duration_bounds(process_ticks, rates)[0] > observation.after_ns - observation.before_ns:
        raise ValueError("counter duration exceeds host bracket")
    deltas = []
    for origin in (probe.rx_tick, probe.tx_tick):
        delta = tick_delta(target_tick, origin)
        if delta == HALF:
            raise ValueError("ambiguous half-wrap")
        delta = delta - MODULUS if delta > HALF else delta
        if _duration_bounds(abs(delta), rates)[1] > max_distance_ns:
            raise ValueError("target outside declared proximity")
        deltas.append(delta)
    if deltas[0] - deltas[1] != process_ticks:
        raise ValueError("ambiguous counter span")
    low = observation.before_ns + _duration_bounds(deltas[0], rates)[0]
    high = observation.after_ns + _duration_bounds(deltas[1], rates)[1]
    if low > high:
        raise ValueError("inconsistent counter envelope")
    return math.floor(low), math.ceil(high)


def map_tick(observations, target_tick, *, target_epoch, rate_hz_bounds, max_distance_ns):
    """Intersect every supplied probe; never discard inconvenient exchanges."""
    if not observations:
        raise ValueError("no clock observations")
    host = (observations[0].host_boot, observations[0].connection)
    seen = set()
    previous = None
    intervals = []
    for observation in observations:
        if (observation.host_boot, observation.connection) != host:
            raise ValueError("host boot or connection changed")
        if observation.reply.request in seen:
            raise ValueError("reused request nonce")
        if previous is not None:
            if observation.before_ns < (previous.cli_after_ns or previous.after_ns):
                raise ValueError("overlapping or reordered host exchanges")
            if observation.reply.seq != previous.reply.seq + 1:
                raise ValueError("probe sequence gap or duplicate")
            if observation.reply.tick_hz != previous.reply.tick_hz:
                raise ValueError("configured counter rate changed")
        seen.add(observation.reply.request)
        intervals.append(
            probe_envelope(
                observation,
                target_tick,
                target_epoch=target_epoch,
                rate_hz_bounds=rate_hz_bounds,
                max_distance_ns=max_distance_ns,
            )
        )
        previous = observation
    low = max(interval[0] for interval in intervals)
    high = min(interval[1] for interval in intervals)
    if low > high:
        raise ValueError("probe envelopes have no common intersection")
    return {
        "conditional_mono_interval_ns": [low, high],
        "interval_width_ns": high - low,
        "status": "conditional_software_counter_only",
        "physical_timing_qualified": False,
        "rate_hz_bounds_assumed": list(rate_hz_bounds),
        "max_distance_ns_assumed": max_distance_ns,
        "target_epoch_declared": list(target_epoch),
        "probe_count": len(observations),
        "rf_acquisition_interval_ns": None,
    }
