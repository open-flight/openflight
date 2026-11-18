"""The camera's depth from an IWR walk is the true range.

An IWR walk's ranges are apparent: bin times resolution, longer than the true range by the
board's range bias (0.066 m on the reference calibration; ``Calibration.range_bias_m``
"subtracts from measured range"). The IWR's own code subtracts it wherever a true range is
wanted (launch_range, shot.py, the moving-range replay). The camera's depth lookup did not:
every ball and club point the camera placed from an IWR walk sat on a sphere 66 mm too
large about the radar, 3.5 % of the depth at 1.9 m (fusion input audit, 17 Nov 2026, C2).

The evidence now carries the bias and the lookup subtracts it. A located tee's evidence is
built from true ranges and carries none. A context frozen before this has no bias recorded
and is read as it was.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from openflight.camera import fusion_processing as fp
from openflight.camera.ball_flight import located_tee_range_evidence
from openflight.camera.range_query import CameraRangeQuery
from openflight.iwr6843 import lcmf
from openflight.iwr6843.club import ClubRangeEvidence
from openflight.iwr6843.lcmf import BallRangeEvidence
from openflight.iwr6843.tracking import BallTrack, Geometry

BIAS_M = 0.066
GEOMETRY = Geometry(8, 8, 2, 4, 64, 0.003, 1)
# a ball walking away at 45 m/s from 1.9 m true (apparent 1.966 m)
TRACK = BallTrack(
    speed_ms=45.0,
    slope_bins=45.0 / GEOMETRY.range_res_m,
    intercept_bins=(1.9 + BIAS_M) / GEOMETRY.range_res_m,
    rms_bins=0.1,
    n_inliers=6,
    t_first=0.001,
    t_last=0.02,
    low_confidence=False,
)
QUERY_S = 0.006


def _apparent(time_s=QUERY_S):
    return TRACK.range_at(time_s, GEOMETRY.range_res_m)


@pytest.mark.parametrize("evidence_type", [BallRangeEvidence, ClubRangeEvidence])
def test_the_camera_s_depth_is_the_walk_s_range_less_the_range_bias(evidence_type):
    query = CameraRangeQuery(evidence_type(TRACK, GEOMETRY, 0.0, range_bias_m=BIAS_M))

    depth = query(QUERY_S)

    assert depth == pytest.approx(_apparent() - BIAS_M)
    assert depth == pytest.approx(1.9 + 45.0 * QUERY_S)
    assert query.diagnostics["queries"][0]["range_bias_m"] == BIAS_M


def test_a_time_from_contact_is_corrected_the_same_way():
    query = CameraRangeQuery(BallRangeEvidence(TRACK, GEOMETRY, 0.002, range_bias_m=BIAS_M))

    assert query.relative(0.004) == pytest.approx(_apparent(0.006) - BIAS_M)


def test_evidence_with_no_bias_gives_the_walk_s_own_range():
    query = CameraRangeQuery(BallRangeEvidence(TRACK, GEOMETRY, 0.0))

    assert query(QUERY_S) == pytest.approx(_apparent())
    assert query.diagnostics["queries"][0]["range_bias_m"] == 0.0


def test_a_located_tee_s_ranges_are_true_already_and_are_not_shifted():
    evidence = located_tee_range_evidence(1.9, 45.0 * 2.23694)

    assert CameraRangeQuery(evidence)(QUERY_S) == pytest.approx(1.9 + 45.0 * QUERY_S, abs=1e-6)


def test_a_bias_that_would_put_the_range_at_or_behind_the_radar_is_refused():
    query = CameraRangeQuery(BallRangeEvidence(TRACK, GEOMETRY, 0.0, range_bias_m=5.0))

    assert query(QUERY_S) is None
    assert query.diagnostics["queries"][0]["refusal"] == "invalid range result"


# The IWR's own stages put their calibration's bias on the evidence they hand the camera.


def test_the_ball_s_range_evidence_carries_the_calibration_s_bias():
    shot = SimpleNamespace(track=TRACK, geometry=GEOMETRY, quality=None, tdm_sign_used=1)
    calibration = SimpleNamespace(tee_range_m=1.9, range_bias_m=BIAS_M)

    result = lcmf._result_from_track("accepted", shot, cal=calibration)

    assert result.range_evidence.range_bias_m == BIAS_M


def test_the_club_s_range_evidence_carries_the_calibration_s_bias():
    from openflight.iwr6843 import club  # noqa: PLC0415
    from tests.test_iwr6843_club_path import (  # noqa: PLC0415
        IMPACT_S,
        OPS_CLUB_MPH,
        _cal,
        _synth_club,
    )

    result = club.estimate_club_path(
        _synth_club(4.0),
        replace(_cal(), range_bias_m=BIAS_M),
        ops_club_speed_mph=OPS_CLUB_MPH,
        impact_t_s=IMPACT_S,
        tdm_sign=1,
    )

    assert result.range_evidence is not None
    assert result.range_evidence.range_bias_m == BIAS_M


# The frozen fusion context keeps it, so a replay places the camera's points where live did.


@pytest.mark.parametrize(
    ("kind", "evidence_type"), [("ball", BallRangeEvidence), ("club", ClubRangeEvidence)]
)
def test_the_frozen_context_keeps_the_bias(kind, evidence_type):
    snapshot = fp._range_snapshot(evidence_type(TRACK, GEOMETRY, 0.002, range_bias_m=BIAS_M), kind)

    restored = fp._restore_range(snapshot, kind)

    assert snapshot["range_bias_m"] == BIAS_M
    assert restored.range_bias_m == BIAS_M
    assert CameraRangeQuery(restored)(QUERY_S) == pytest.approx(_apparent() - BIAS_M)


def test_a_context_frozen_before_the_bias_was_recorded_is_read_as_it_was():
    snapshot = fp._range_snapshot(BallRangeEvidence(TRACK, GEOMETRY, 0.002), "ball")
    del snapshot["range_bias_m"]

    restored = fp._restore_range(snapshot, "ball")

    assert restored.range_bias_m == 0.0
    assert CameraRangeQuery(restored)(QUERY_S) == pytest.approx(_apparent())
