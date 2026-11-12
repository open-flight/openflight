"""Current signed support is an image witness, never anatomical identity."""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from test_ferrule_diagnostics import band_frame

from openflight.camera import (
    club_acquisition,
    club_diagnostics as diagnostic,
    impact_live,
    impact_location as il,
    impact_placement as ip,
    impact_session,
)


def witness(frame, background, axis, candidate):
    return diagnostic._attachment_witness(  # pylint: disable=protected-access
        frame,
        background,
        np.zeros_like(frame, dtype=float),
        axis,
        candidate,
        background_frame_indices=range(8),
        view_id="current-test-view",
    )


def fixture():
    frame, axis = band_frame()
    candidate = diagnostic._ferrule_band(frame, axis)["raw_candidates"][0]  # pylint: disable=protected-access
    return frame, axis, candidate


def test_thin_bright_shaft_support_is_unqualified_and_keeps_source_context():
    frame, axis, candidate = fixture()
    before = frame.copy()
    result = witness(frame, np.full_like(frame, 80, dtype=float), axis, candidate)
    assert result["status"] == "compatible_image_pattern_not_identity"
    assert result["support_rows"] == 12
    assert result["longest_support_run"] == 12
    assert result["terminal_gap_rows"] == result["largest_gap_rows"] == 0
    assert result["measurement_eligible"] is False
    assert result["anatomical_identity"] == "unresolved"
    assert result["background_frame_indices"] == list(range(8))
    assert result["view_id"] == "current-test-view"
    assert result["rows"][0]["positive_half_height_width_px"] == pytest.approx(7.0)
    assert np.array_equal(frame, before)
    json.dumps(result, allow_nan=False)


def test_same_pixels_opposite_background_polarity_changes_witness_not_identity():
    frame, axis, candidate = fixture()
    frame[34:46, 47:54] = 100
    positive, negative = np.full_like(frame, 80, dtype=float), np.full_like(frame, 80, dtype=float)
    positive[34:46, 47:54], negative[34:46, 47:54] = 60, 140
    plus, minus = (
        witness(frame, positive, axis, candidate),
        witness(frame, negative, axis, candidate),
    )
    assert plus["support_rows"] == 12
    assert minus["support_rows"] == 0
    assert plus["rows"][0]["positive_peak_dn"] == pytest.approx(40)
    assert minus["rows"][0]["positive_peak_dn"] == pytest.approx(-40)
    assert (
        plus["rows"][0]["abs_foreground_width_samples"]
        == minus["rows"][0]["abs_foreground_width_samples"]
    )
    assert plus["anatomical_identity"] == minus["anatomical_identity"] == "unresolved"


@pytest.mark.parametrize("hidden_label", ["shaft", "thin_sleeve", "edge_on_head"])
def test_same_looking_adversaries_cannot_be_physically_classified(hidden_label):
    frame, axis, candidate = fixture()
    result = witness(frame, np.full_like(frame, 80, dtype=float), axis, candidate)
    assert hidden_label
    assert result["support_rows"] == 12
    assert result["anatomical_identity"] == "unresolved"
    assert result["measurement_eligible"] is False


@pytest.mark.parametrize(
    "case,reason",
    [
        ("broad", "broad_positive_region"),
        ("glare", "saturated_context"),
        ("weak", "positive_peak_below_threshold"),
        ("clipped", "cross_section_clipped"),
    ],
)
def test_failed_ridge_rows_are_named_without_becoming_anatomical_refusals(case, reason):
    frame, axis, candidate = fixture()
    if case == "broad":
        frame[34:46, 45:56] = 180
    elif case == "glare":
        frame[34:46, 47:54] = 255
    elif case == "weak":
        frame[34:46, 47:54] = 90
    else:
        axis["end_px"] = (2.0, 45.0)
    result = witness(frame, np.full_like(frame, 80, dtype=float), axis, candidate)
    assert result["support_rows"] == 0
    assert all(row["reason"] == reason for row in result["rows"])
    assert result["anatomical_identity"] == "unresolved"


def test_missing_rows_are_not_bridged_and_actual_gaps_are_retained():
    frame, axis, candidate = fixture()
    frame[37:39, 47:54] = 80
    frame[44:46, 47:54] = 80
    result = witness(frame, np.full_like(frame, 80, dtype=float), axis, candidate)
    assert result["support_rows"] == 8
    assert result["largest_gap_rows"] == result["terminal_gap_rows"] == 2
    assert result["longest_support_run"] == 5


def observation_fixture(monkeypatch):
    from test_club_diagnostics import clip

    frame, axis, _candidate = fixture()
    frame[58:61, 47:54] = 30
    current = clip()
    current.prepared.frames = np.full((12, 110, 110), 80, np.uint8)
    current.prepared.frames[8:] = frame
    monkeypatch.setattr(
        club_acquisition,
        "current_hypotheses",
        lambda *_a, **_kw: [
            {
                "ball_identity_branch": "no_ball_veto_available",
                "axis": axis,
                "parts": None,
                "physical_pose": None,
                "strike": None,
            }
        ],
    )
    return current


def test_actual_observer_attaches_witness_to_every_ring_without_selecting(monkeypatch):
    current = observation_fixture(monkeypatch)
    result = diagnostic.analyse_clip(current)
    for record in result["frames"]:
        band = record["ferrule_band"]
        assert band["reason"] == "ambiguous_dark_bands"
        assert len(band["raw_candidates"]) == 2
        assert band["centre_px"] is band["usable_point_px"] is None
        assert record["association"]["selected_identity"] is None
        for candidate in band["raw_candidates"]:
            extra = candidate["attachment_witness"]
            assert extra["view_id"] == record["identity"]["view_id"]
            assert extra["background_frame_indices"] == list(range(8))
            assert extra["measurement_eligible"] is False
    json.dumps(result, allow_nan=False)


def test_witness_bearing_logger_does_not_change_published_reading(monkeypatch):
    pixels = observation_fixture(monkeypatch)
    current = impact_session.Clip("shot", Path("unused"), "unused", club="7-iron")
    current.prepared, current.extra = pixels.prepared, pixels.extra
    current.prepared.contact = il.ContactEstimate("ok", "ok", last_rest_frame=8, contact_frame=9)
    current.prepared.camera = SimpleNamespace(source="nominal_uncalibrated")
    current.face = il.FaceInputs.priors("7-iron")
    orientation = ip.orientation_for_shot(current.face, {}, club="7-iron")
    monkeypatch.setattr(
        ip,
        "place_clip",
        lambda *_: (
            ip.ImpactPlacement("ok", "ok", impact_offset_mm=4, impact_offset_sigma_mm=2),
            orientation,
            None,
        ),
    )
    readings = []
    for enabled in (False, True):
        analyser = impact_live.LiveAnalyser(club_part_diagnostics=enabled)
        monkeypatch.setattr(analyser, "_prepare", lambda _: current)
        readings.append(analyser.analyse({"shot_number": 1, "session_uuid": "test"}))
    extra = readings[1].pop("club_part_diagnostics")
    assert extra["frames"][0]["ferrule_band"]["raw_candidates"][0]["attachment_witness"]
    for reading in readings:
        reading.pop("analysis_ms")
        reading.pop("stages_ms")
    assert readings[0] == readings[1]


def test_censored_broad_context_cannot_certify_thin_or_zero_width():
    frame, axis, candidate = fixture()
    frame[34:46, 20:80] = 180
    result = witness(frame, np.full_like(frame, 80, dtype=float), axis, candidate)
    row = result["rows"][0]
    assert row["positive_half_height_width_px"] is None
    assert row["abs_foreground_width_samples"] == 17
    assert row["abs_foreground_censored"] is True
    assert row["abs_foreground_width_px"] is None
    assert not row["supported"]
