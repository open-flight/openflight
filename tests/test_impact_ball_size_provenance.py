"""Range-constrained diameter is not independent evidence of the supplied range.

The detector is spied at its real session caller boundary: no image fitting or
placement optimizer runs. This tests provenance, not physical range accuracy.
"""

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import club_motion, impact_live, impact_session as session


@pytest.mark.parametrize("range_m", [2.0, 2.2])
def test_range_constrained_ball_size_comparison_is_explicitly_not_independent(monkeypatch, range_m):
    calls = []

    def detector(_frames, *, expected_diameter_px=None):
        calls.append(expected_diameter_px)
        return SimpleNamespace(x=32.0, y=20.0, diameter_px=expected_diameter_px)

    monkeypatch.setattr(club_motion, "detect_reference_ball", detector)
    clip = session.Clip("shot", Path("unused.npz"), "unused.npz")
    camera = SimpleNamespace(focal_px=1000.0)
    ball = session._find_ball(  # pylint: disable=protected-access
        clip, np.zeros((3, 40, 64), dtype=np.uint8), camera, None, range_m, {}
    )

    assert calls == [1000.0 * session.il.BALL_DIAMETER_MM / (range_m * 1000.0)]
    assert ball.diameter_px == calls[0]
    assert clip.ball_source == "detector_at_the_range_size"
    row = session.result_row(clip, None, None)
    expected = {
        "status": "not_independent",
        "reason": "diameter_fit_constrained_by_supplied_range",
    }
    assert row.get("ball_size_input_decision") == expected
    analyser = impact_live.LiveAnalyser()
    monkeypatch.setattr(analyser, "_prepare", lambda _job: clip)
    assert analyser.analyse({}).get("ball_size_input_decision") == expected


@pytest.mark.parametrize("source", ["detector", "ladder_verdict", "command_line", ""])
def test_unconstrained_or_unknown_diameter_does_not_establish_range_independence(source):
    clip = session.Clip("shot", Path("unused.npz"), "unused.npz", ball_source=source)
    assert session.result_row(clip, None, None).get("ball_size_input_decision") == {
        "status": "independence_not_established",
        "reason": "independent_diameter_and_range_provenance_not_established",
    }
