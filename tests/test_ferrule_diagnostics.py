"""Known image bands are conditional candidates, never physical club geometry."""

import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import (
    club_diagnostics as diagnostic,
    impact_live,
    impact_location as il,
    impact_placement as ip,
    impact_session,
)


def band_frame(*, horizontal=False):
    yy, xx = np.indices((110, 110))
    along, across = (xx, yy) if horizontal else (yy, xx)
    frame = np.full((110, 110), 80, np.uint8)
    stripe = abs(across - 50) <= 3
    frame[stripe & (along >= 20) & (along <= 45)] = 180
    frame[stripe & (along >= 46) & (along <= 53)] = 30
    frame[stripe & (along >= 54) & (along <= 90)] = 160
    axis = {
        "direction_px": (1.0, 0.0) if horizontal else (0.0, 1.0),
        "end_px": (45.0, 50.0) if horizontal else (50.0, 45.0),
        "support_pixels_px": [(y, 50) if horizontal else (50, y) for y in range(20, 46)],
    }
    return frame, axis


@pytest.mark.parametrize("horizontal", [False, True])
def test_known_pixel_band_centre_length_angle_and_contrast(horizontal):
    frame, axis = band_frame(horizontal=horizontal)
    before = frame.copy()
    observed = diagnostic._ferrule_band(frame, axis)  # pylint: disable=protected-access
    assert observed["status"] == "conditional_image_candidate"
    assert observed["centre_px"] == pytest.approx((49.5, 50) if horizontal else (50, 49.5))
    assert observed["band_length_px"] == pytest.approx(8.0)
    assert observed["shaft_angle_deg"] == pytest.approx(0 if horizontal else 90)
    assert observed["upper_contrast_dn"] == pytest.approx(150)
    assert observed["lower_contrast_dn"] == pytest.approx(130)
    assert observed["measurement_eligible"] is False
    assert observed["usable_point_px"] == observed["centre_px"]
    assert np.array_equal(frame, before)


@pytest.mark.parametrize(
    "case,reason",
    [
        ("axis", "missing_shaft_axis"),
        ("endpoint", "missing_axis_endpoint"),
        ("support", "missing_shaft_support"),
        ("border", "profile_crosses_image_border"),
        ("flat", "no_supported_dark_band"),
        ("recovery", "missing_band_crossings_or_contrast"),
        ("multiple", "ambiguous_dark_bands"),
    ],
)
def test_missing_or_ambiguous_band_retains_no_qualified_point(case, reason):
    frame, axis = band_frame()
    if case == "axis":
        axis = None
    elif case == "endpoint":
        axis["end_px"] = None
    elif case == "support":
        axis["support_pixels_px"] = []
    elif case == "border":
        axis["end_px"] = (0.0, 45.0)
    elif case == "flat":
        frame[:] = 80
    elif case == "recovery":
        frame[46:, 47:54] = 30
    elif case == "multiple":
        frame[58:61, 47:54] = 30
    observed = diagnostic._ferrule_band(frame, axis)  # pylint: disable=protected-access
    assert observed["status"] == "unavailable"
    assert observed["reason"] == reason
    assert observed["centre_px"] is None
    assert observed["measurement_eligible"] is False


def test_weak_structural_band_is_retained_but_not_usable_for_motion():
    frame, axis = band_frame()
    frame[46:54, 47:54] = 160
    frame[54:, 47:54] = 180
    observed = diagnostic._ferrule_band(frame, axis)  # pylint: disable=protected-access
    assert observed["status"] == "conditional_image_candidate"
    assert observed["centre_px"] is not None
    assert observed["upper_contrast_dn"] == pytest.approx(20)
    assert observed["quality_screen_passed"] is False
    assert observed["usable_point_px"] is None


def test_strong_band_with_insufficient_current_shaft_support_is_not_usable():
    frame, axis = band_frame()
    axis["support_pixels_px"] = [(50, y) for y in range(40, 46)]
    observed = diagnostic._ferrule_band(frame, axis)  # pylint: disable=protected-access
    assert observed["centre_px"] is not None
    assert observed["upper_contrast_dn"] == 150
    assert not observed["quality_screen_passed"]
    assert observed["usable_point_px"] is None


def test_existing_extension_option_reaches_normal_worker_settings(monkeypatch):
    import argparse

    calls = []

    def runner(_callback, *, settings):
        calls.append(settings)
        return object()

    monkeypatch.setattr(impact_live, "ProcessRunner", runner)
    for args in ([], ["--impact-club-part-diagnostics"]):
        extension = impact_live.ImpactLiveExtension()
        parser = argparse.ArgumentParser()
        extension.add_arguments(parser)
        extension.configure(parser.parse_args(args), parser)
        extension.dispatcher.warm()
    assert calls == [
        {"club_part_diagnostics": False, "multiframe_comparison": False},
        {"club_part_diagnostics": True, "multiframe_comparison": False},
    ]


def test_existing_observer_retains_candidate_and_authoritative_frame_identity():
    from test_club_diagnostics import clip

    current = clip()
    before = current.prepared.frames.copy()
    result = diagnostic.analyse_clip(current)
    assert result["image_vertical_motion_reversal"] == {
        "status": "unavailable_identity_not_selected",
        "value": None,
        "interpretation": "candidate image points do not establish a continuous object identity or turf contact",
    }
    for record in result["frames"]:
        assert "ferrule_band" in record
        assert record["ferrule_band"]["measurement_eligible"] is False
        assert record["identity"]["capture_sha256"] == "a" * 64
        assert record["coordinate_mapping"]["coordinate_frame"] == "prepared_analysis_pixels"
    assert np.array_equal(current.prepared.frames, before)
    decoded = json.loads(json.dumps(result, allow_nan=False))
    for record in decoded["frames"]:
        band = record["ferrule_band"]
        if band["status"] == "unavailable" or not band["quality_screen_passed"]:
            assert band["usable_point_px"] is None


def test_live_enabled_diagnostics_preserve_every_published_value_and_input(monkeypatch):
    from test_club_diagnostics import clip

    pixels = clip()
    current = impact_session.Clip("shot", Path("unused"), "unused", club="7-iron", shot_number=7)
    current.prepared, current.extra = pixels.prepared, pixels.extra
    current.prepared.contact = il.ContactEstimate("ok", "ok", last_rest_frame=8, contact_frame=9)
    current.prepared.camera = SimpleNamespace(source="nominal_uncalibrated")
    current.face = il.FaceInputs.priors("7-iron")
    orientation = ip.orientation_for_shot(current.face, {}, club="7-iron")
    calls = []

    def placement(observed_clip, _shot, _start, *, multiframe_comparison):
        assert multiframe_comparison is False
        calls.append(observed_clip)
        return (
            ip.ImpactPlacement(
                "ok",
                "ok",
                impact_offset_mm=4.0,
                impact_offset_sigma_mm=2.0,
                height_status="ok",
                height_reason="ok",
                impact_height_mm=3.0,
                impact_height_sigma_mm=5.0,
            ),
            orientation,
            None,
        )

    monkeypatch.setattr(ip, "place_clip", placement)
    job = {"shot_number": 7, "session_uuid": "session-test"}
    off = impact_live.LiveAnalyser()
    on = impact_live.LiveAnalyser(club_part_diagnostics=True)
    monkeypatch.setattr(off, "_prepare", lambda _: current)
    monkeypatch.setattr(on, "_prepare", lambda _: current)
    baseline, observed = off.analyse(job), on.analyse(job)
    extra = observed.pop("club_part_diagnostics")
    assert extra["owner"] == {"session_uuid": "session-test", "shot_number": 7}
    for record in (baseline, observed):
        record.pop("analysis_ms")
        record.pop("stages_ms")
    assert observed == baseline
    assert calls == [current, current]
    assert json.loads(json.dumps(extra, allow_nan=False))["owner"]["shot_number"] == 7
