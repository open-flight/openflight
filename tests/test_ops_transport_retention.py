"""Actual FFT/motion processing separates receipt delay from missing approach IQ."""

from dataclasses import asdict, replace

import pytest

from openflight.ops_speed_track import ops_speed_track
from openflight.rolling_buffer.processor import RollingBufferProcessor
from tests.test_ops_motion_tracks import swing_capture


def test_ops_receipt_delay_keeps_same_iq_header_relative_times_and_motion():
    capture = replace(swing_capture(67, 78), trigger_type="hardware", timestamp=100.0)
    delayed = replace(capture, timestamp=100.9)
    first = RollingBufferProcessor().process_capture(capture)
    second = RollingBufferProcessor().process_capture(delayed)
    assert first is not None and second is not None
    assert first.ball_speed_mph == second.ball_speed_mph
    assert first.club_speed_mph == second.club_speed_mph
    assert asdict(first.motion) == asdict(second.motion)
    assert asdict(first.impact) == asdict(second.impact)
    assert capture.i_samples == delayed.i_samples and capture.q_samples == delayed.q_samples
    assert (capture.sample_time, capture.trigger_time) == (
        delayed.sample_time,
        delayed.trigger_time,
    )


def test_missing_ops_approach_retains_ball_but_not_club_or_native_contact():
    capture = replace(swing_capture(67, 78), trigger_type="hardware")
    full = RollingBufferProcessor().process_capture(capture)
    assert full is not None and full.club_speed_mph == pytest.approx(78, abs=2)
    start = 1800  # 60ms: after this fixture's actual club return ends, before ball onset.
    truncated = replace(
        capture,
        sample_time=capture.sample_time + start / 30_000,
        i_samples=capture.i_samples[start:],
        q_samples=capture.q_samples[start:],
    )
    result = RollingBufferProcessor().process_capture(truncated)
    assert result is not None
    assert result.ball_speed_mph == pytest.approx(full.ball_speed_mph, abs=1)
    assert result.club_speed_mph is None and result.motion.club is None
    assert result.impact.source == "unavailable" and result.impact.timestamp_ms is None
    assert ops_speed_track(result) is None
