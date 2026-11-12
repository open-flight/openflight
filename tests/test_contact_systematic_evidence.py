"""Preserve existing refit timing evidence without running a launch optimizer."""

from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import ball_launch_fallback as fallback


def fixture(monkeypatch, *, refused=False):
    camera = SimpleNamespace(
        focal_px=1000.0,
        pitch_deg=0.0,
        roll_correction_deg=0.0,
        origin_lfu=(0.0, 0.0, 0.0),
        shift=0.0,
    )
    geometry = SimpleNamespace(
        focal_rel_sd=0.1,
        pitch_sd_deg=0.0,
        roll_sd_deg=0.0,
        ball_distance_sd_m=0.0,
        ops_lfu=(0.0, 0.0, 0.0),
        pitch_source="observer",
        distance_source="observer",
        rest_px=(1.0, 1.0),
        rest_diameter_px=20.0,
        rest_centre_kind="observer",
        horizontal_offset_deg=0.0,
        horizontal_offset_sd_deg=0.0,
    )
    base = fallback._Fit(20.0, 0.0, 40.0, 0.001, 0.0, None, (1.0, 1.0, 1.0), 0.0001)
    calls = []

    def pose(_geometry, **changes):
        shifted = SimpleNamespace(**vars(camera))
        shifted.shift = (changes.get("focal_scale", 1.0) - 1.0) * 0.02
        return shifted, np.zeros(3), 2.0

    def fitted(*_args, **kwargs):
        shift = kwargs["camera"].shift
        calls.append(shift)
        if refused and shift > 0.0:
            return None
        return fallback._Fit(
            base.vertical_deg,
            base.horizontal_deg,
            base.speed_ms,
            base.contact_s + shift,
            base.residual_px,
            base.ops_misfit_mph,
            base.stat_sd,
            base.contact_sd_s,
        )

    monkeypatch.setattr(fallback, "pose", pose)
    monkeypatch.setattr(fallback, "fit_launch", fitted)
    return geometry, base, calls


def test_same_angles_shifted_contact_is_retained_with_capture_support(monkeypatch):
    geometry, base, calls = fixture(monkeypatch)
    evidence = {"capture_exposure_centres_s": [0.0, 0.01]}
    effects = fallback._systematics([], geometry, None, base, None, evidence)
    assert effects == {"focal_length": (0.0, 0.0)}
    assert len(calls) == 2
    high, low = evidence["sources"]["focal_length"]
    assert high["contact_delta_ms"] == pytest.approx(2.0)
    assert low["contact_delta_ms"] == pytest.approx(-2.0)
    assert high["status"] == "within_capture"
    assert low["status"] == "outside_capture"
    assert evidence["reference"] == "base_fit_before_lit_cap_correction"


def test_refused_refit_and_unexecuted_side_are_named_without_extra_calls(monkeypatch):
    geometry, base, calls = fixture(monkeypatch, refused=True)
    geometry.pitch_sd_deg = 1.0
    evidence = {"capture_exposure_centres_s": [0.0, 0.01]}
    effects = fallback._systematics([], geometry, None, base, None, evidence)
    assert np.isinf(effects["focal_length"][0])
    assert len(calls) == 1
    assert [row["status"] for row in evidence["sources"]["focal_length"]] == [
        "refused",
        "not_evaluated",
    ]
    assert all(row["status"] == "not_evaluated" for row in evidence["sources"]["pitch"])


def test_ops_variant_settings_and_existing_call_count_are_retained(monkeypatch):
    geometry, base, calls = fixture(monkeypatch)
    evidence = {"capture_exposure_centres_s": [0.0, 0.01]}
    effects = fallback._systematics([], geometry, 90.0, base, None, evidence)
    assert len(calls) == 6
    assert list(effects) == ["focal_length", "ops_speed", "ops_reading_time"]
    variants = evidence["sources"]["ops_reading_time"]
    assert [row["variant"]["ops_reading_s"] for row in variants] == list(
        fallback.OPS_READING_SPAN_S
    )
    assert all(row["status"] == "within_capture" for row in variants)


def test_caller_serializes_additive_evidence_with_identical_publication(monkeypatch):
    geometry, _base, calls = fixture(monkeypatch)
    track = [fallback.TrackPoint(i, 0.003 + i * 0.001, 1.0, 1.0, 20.0, 100.0) for i in range(8)]
    monkeypatch.setattr(fallback, "track_launch_ball", lambda *_args, **_kwargs: track)
    monkeypatch.setattr(fallback, "rest_highlight_offset", lambda *_args: None)
    monkeypatch.setattr(fallback, "_speed_check", lambda *_args: {})
    monkeypatch.setattr(fallback, "_first_moved_witness", lambda *_args: {"status": "observer"})
    kwargs = dict(
        exposure_us=300,
        first_post_index=2,
        geometry=geometry,
        ops_radial_mph=None,
    )
    frames = np.zeros((12, 2, 2), dtype=np.uint8)
    stamps = 1_000_000_000 + np.arange(12) * 1_000_000
    result = fallback.estimate_camera_ball_launch(frames, stamps, **kwargs).to_dict()
    count = len(calls)
    systematics = fallback._systematics
    monkeypatch.setattr(fallback, "_systematics", lambda *args: systematics(*args[:5]))
    legacy = fallback.estimate_camera_ball_launch(frames, stamps, **kwargs).to_dict()
    assert len(calls) == 2 * count
    evidence = result["uncertainty"].pop("contact_time_systematics")
    legacy["uncertainty"].pop("contact_time_systematics")
    assert evidence["sources"]["focal_length"][0]["contact_delta_ms"] == pytest.approx(2.0)
    assert result["contact"]["sigma_basis"] == "statistical_fit_covariance_only"
    assert result["contact"]["sigma_ms"] == 0.1
    assert result == legacy
