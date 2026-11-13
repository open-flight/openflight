"""Synthetic conditional translations and bounded placement diagnostic wiring."""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import impact_location as il, impact_placement as ip


def observation(index, time):
    slopes = np.array([-2.0, 0.7]) if time < 0 else np.array([-0.6, -0.4])
    return {
        "frame": index,
        "time_ms": time,
        "exposure_ms": 0.1,
        "model_phase": "pre" if time < 0 else "post",
        "position_mm": (np.array([4.0, -3.0]) + slopes * time).tolist(),
        "conditional_covariance_mm2": [[2.0, 0.4], [0.4, 1.0]],
    }


def test_linear_comparison_uses_actual_time_and_full_covariance():
    from openflight.camera import impact_multiframe as mf

    rows = [observation(i, t) for i, t in enumerate([-6.1, -3.7, -1.2, 1.5, 4.8])]
    result = mf._regress(rows, 0.0)
    assert result["contact_position_mm"] == pytest.approx([4, -3])
    assert result["pre_slope_mm_per_ms"] == pytest.approx([-2, 0.7])
    assert result["post_slope_mm_per_ms"] == pytest.approx([-0.6, -0.4])
    assert result["pre_only_contact_position_mm"] == pytest.approx([4, -3])
    assert result["rank"] == 6
    assert result["residual_degrees_of_freedom"] == 4
    assert np.max(np.abs(result["residual_mm"])) < 1e-12
    json.dumps(result, allow_nan=False)


def test_off_diagonal_covariance_couples_axis_estimates():
    from openflight.camera import impact_multiframe as mf

    rows = [observation(i, t) for i, t in enumerate([-6, -3, -1, 1, 4])]
    rows[0]["position_mm"][0] += 2
    for i, row in enumerate(rows):
        row["conditional_covariance_mm2"] = [
            [2.0 + i, (-1) ** i * 0.8],
            [(-1) ** i * 0.8, 1.0 + i * 0.1],
        ]
    normal, rhs = np.zeros((6, 6)), np.zeros(6)
    for row in rows:
        t = row["time_ms"]
        basis = np.array([1.0, min(t, 0), max(t, 0)])
        precision = np.linalg.inv(row["conditional_covariance_mm2"])
        normal += np.kron(np.outer(basis, basis), precision)
        rhs += np.kron(basis, precision @ row["position_mm"])
    expected = np.linalg.solve(normal, rhs)
    regression = mf._regress(rows, 0)
    actual = np.concatenate(
        [
            regression[key]
            for key in ("contact_position_mm", "pre_slope_mm_per_ms", "post_slope_mm_per_ms")
        ]
    )
    assert actual == pytest.approx(expected)
    coupled = actual[:2]
    for row in rows:
        covariance = row["conditional_covariance_mm2"]
        row["conditional_covariance_mm2"] = [[covariance[0][0], 0.0], [0.0, covariance[1][1]]]
    diagonal = mf._regress(rows, 0)["contact_position_mm"]
    assert diagonal[1] == pytest.approx(-3)
    assert abs(coupled[1] - diagonal[1]) > 0.01
    for row in rows:
        row["conditional_covariance_mm2"] = np.eye(2).tolist()
    unweighted = mf._regress(rows, 0)["contact_position_mm"]
    assert not np.allclose(coupled, unweighted)


@pytest.mark.parametrize(
    "times,reason",
    [([-3, -2, -1, 1], "insufficient_model_post"), ([-1, -1, -1, 1, 1], "rank_deficient")],
)
def test_regression_refusals(times, reason):
    from openflight.camera import impact_multiframe as mf

    with pytest.raises(ValueError, match=reason):
        mf._regress([observation(i, t) for i, t in enumerate(times)], 0.0)


def fake_comparison():
    stamps = tuple(1_000_000_000 + i * 1_000_000 for i in range(30))
    shot = SimpleNamespace(
        frames=np.zeros((30, 2, 2)),
        frame_timestamps_ns=stamps,
        frame_exposure_us=(100.0,) * 30,
        window=tuple(range(4, 16)),
        contact=SimpleNamespace(last_rest_frame=14),
        contact_fraction=0.5,
        contact_fraction_sigma=0.1,
        contact_fraction_source="given",
        contact_time_basis="exposure_centres",
        frame_clock_source="sensor_timestamp_model_centres",
        frame_clock_error=None,
    )
    shot.frame_time_ms = lambda index: index + 0.05
    shot.frame_exposure_ms = lambda index: 0.1
    shot.contact_ms = lambda fraction=None: 14.05 + (0.5 if fraction is None else fraction)
    calls = []

    def fit(index):
        t = shot.frame_time_ms(index) - shot.contact_ms()
        row = observation(index, t)
        return SimpleNamespace(
            frame=index,
            toe_mm=row["position_mm"][0],
            up_mm=row["position_mm"][1],
            normal_mm=t * 10,
            covariance_mm2=np.array(row["conditional_covariance_mm2"]),
            edges={part: {"accepted": 30} for part in ("toe", "sole")},
        )

    def fit_frame(_inputs, record, start, normal, velocity, *, coarse):
        assert coarse is True
        elapsed = shot.frame_time_ms(record.index) - shot.contact_ms()
        factor = 1.0 if elapsed <= 0 else il.POST_IMPACT_SPEED_FRACTION
        assert normal == pytest.approx(10.0 * factor * elapsed)
        assert velocity == pytest.approx(np.array([2.0, 1.0, 10.0]) * factor)
        assert start == pytest.approx(
            np.array([4.0, -3.0]) - np.array([2.0, 1.0]) * factor * elapsed
        )
        calls.append(record.index)
        return fit(record.index)

    placer = SimpleNamespace(
        shot=shot,
        frame=lambda i: SimpleNamespace(index=i, time_ms=shot.frame_time_ms(i), masked="test_mask"),
        fit_frame=fit_frame,
        velocity=lambda _inputs: np.array([2.0, 1.0, 10.0]),
    )
    solution = SimpleNamespace(
        fits={14: fit(14), 15: fit(15)},
        strike=(4.0, -3.0),
        normal_speed=10.0,
        in_plane_velocity=np.array([2.0, 1.0, 0.0]),
    )
    return placer, SimpleNamespace(fraction=0.5), solution, np.eye(3), calls


def test_bounded_comparison_retains_evidence_and_sensitivity():
    from openflight.camera import impact_multiframe as mf

    placer, inputs, solution, axes, calls = fake_comparison()
    result = mf.compare(placer, inputs, solution, axes, ip.MIN_EDGE_SAMPLES)
    assert result["status"] == "conditional_model_comparison"
    assert len(result["scheduled_frames"]) <= 7
    assert len(calls) <= 5
    assert result["candidate_minus_baseline_mm"] == pytest.approx([0, 0], abs=1e-10)
    assert result["physical_phase_qualified"] is False
    assert result["sensitivity"]["fixed_fits_only"] is True
    assert len(result["frames"]) == len(result["scheduled_frames"])
    assert all(row["masked"] == "test_mask" for row in result["frames"])
    second = mf.compare(placer, inputs, solution, axes, ip.MIN_EDGE_SAMPLES)
    assert result["scheduled_frames"] == second["scheduled_frames"]
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("frame_timestamps_ns", None, "missing_recorded_clock_or_exposure"),
        ("frame_exposure_us", None, "missing_recorded_clock_or_exposure"),
        ("frame_exposure_us", (float("nan"),) * 30, "invalid_recorded_clock_or_exposure"),
        ("frame_timestamps_ns", (100,) * 30, "invalid_recorded_clock_or_exposure"),
    ],
)
def test_clock_refusal_is_strict_json(field, value, reason):
    from openflight.camera import impact_multiframe as mf

    placer, inputs, solution, axes, calls = fake_comparison()
    setattr(placer.shot, field, value)
    result = mf.compare(placer, inputs, solution, axes, ip.MIN_EDGE_SAMPLES)
    assert result["reason"] == reason
    assert not calls
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize(
    "change,reason",
    [
        ("carried", "carried_toe"),
        ("sole", "unsupported_sole"),
        ("covariance", "invalid_covariance"),
    ],
)
def test_unsupported_fits_are_not_observations(change, reason):
    from openflight.camera import impact_multiframe as mf

    placer, inputs, solution, axes, _calls = fake_comparison()
    for fit in solution.fits.values():
        if change == "carried":
            fit.edges["toe"]["carried_from_frame"] = 13
        elif change == "sole":
            fit.edges["sole"]["accepted"] = 0
        else:
            fit.covariance_mm2[0, 0] = float("nan")
    result = mf.compare(placer, inputs, solution, axes, ip.MIN_EDGE_SAMPLES)
    rejected = [r for r in result["frames"] if r["frame"] in (14, 15)]
    assert all(r["reason"] == reason for r in rejected)
    assert all("position_mm" not in r for r in rejected)
    json.dumps(result, allow_nan=False)


def test_model_overlap_not_used_and_extra_failure_is_retained():
    from openflight.camera import impact_multiframe as mf

    placer, inputs, solution, axes, _calls = fake_comparison()
    placer.shot.contact_fraction_sigma = 0.6

    def fail(*_args, **_kwargs):
        raise RuntimeError("private bad data")

    placer.fit_frame = fail
    result = mf.compare(placer, inputs, solution, axes, ip.MIN_EDGE_SAMPLES)
    assert result["status"] == "withheld"
    assert len(result["scheduled_frames"]) == 7
    assert result["extra_fit_count"] == 5
    assert any(
        row["reason"] == "model_exposure_overlaps_contact_interval" for row in result["frames"]
    )
    assert any(row["reason"] == "extra_fit_failed_RuntimeError" for row in result["frames"])
    assert "private bad data" not in json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("stamp", [0, -1, 1.0, "1000000000", True])
def test_timestamp_is_positive_integer_not_coerced(stamp):
    from openflight.camera import impact_multiframe as mf

    placer, inputs, solution, axes, calls = fake_comparison()
    placer.shot.frame_timestamps_ns = (stamp,) + placer.shot.frame_timestamps_ns[1:]
    result = mf.compare(placer, inputs, solution, axes, ip.MIN_EDGE_SAMPLES)
    assert result["reason"] == "invalid_recorded_clock_or_exposure"
    assert not calls
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("covariance", [[[1, 2], [2, 1]], [[1, 1], [1, 1]], [[1, 0], [1, 1]]])
def test_non_positive_or_asymmetric_covariance_is_refused(covariance):
    from openflight.camera import impact_multiframe as mf

    _placer, _inputs, solution, _axes, _calls = fake_comparison()
    fit = solution.fits[14]
    fit.covariance_mm2 = covariance
    with pytest.raises(ValueError, match="invalid_covariance"):
        mf._supported_fit(fit, ip.MIN_EDGE_SAMPLES)


def test_epoch_subtracted_as_integers_before_float_and_centres_validated():
    from openflight.camera import impact_multiframe as mf

    placer, inputs, _solution, _axes, _calls = fake_comparison()
    shot = placer.shot
    shot.frame_timestamps_ns = tuple(10**18 + i for i in range(30))
    shot.frame_time_ms = lambda i: i * 1e-6 + 0.05
    shot.contact_ms = lambda fraction: (14 + fraction) * 1e-6 + 0.05
    scheduled, contact, _bounds = mf._schedule(shot, inputs.fraction)
    assert contact == pytest.approx(0.0500145)
    assert [row["sensor_timestamp_ns"] for row in scheduled] == [10**18 + 14, 10**18 + 15]
    shot.frame_time_ms = lambda _i: 1.0
    with pytest.raises(ValueError, match="invalid_model_exposure_centres"):
        mf._schedule(shot, inputs.fraction)


@pytest.mark.parametrize("source,sigma", [("uniform_midpoint", None), ("supplied_fit_sigma", 0.2)])
def test_contact_interval_labels_cover_priors_and_fit_uncertainty(source, sigma):
    from openflight.camera import impact_multiframe as mf

    placer, inputs, solution, axes, _calls = fake_comparison()
    placer.shot.contact_fraction_source = source
    placer.shot.contact_fraction_sigma = sigma
    result = mf.compare(placer, inputs, solution, axes, ip.MIN_EDGE_SAMPLES)
    assert result["status"] == "conditional_model_comparison"
    assert result["contact_fraction_source"] == source
    assert "prior" in result["contact_uncertainty_scope"]
    assert "not bounded" in result["contact_uncertainty_scope"]
    assert "model_contact_interval_ms" in result
    assert "model_statistical_interval_ms" not in result


@pytest.mark.parametrize("value", [1, "true", None, np.bool_(True)])
def test_public_opt_in_requires_python_boolean(value):
    with pytest.raises(ValueError, match="multiframe_comparison must be boolean"):
        ip.place_impact(None, None, scene=None, multiframe_comparison=value)
    from openflight.camera.impact_live import LiveAnalyser

    with pytest.raises(ValueError, match="multiframe_comparison must be boolean"):
        LiveAnalyser(multiframe_comparison=value)
