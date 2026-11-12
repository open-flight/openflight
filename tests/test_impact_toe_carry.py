"""Observe actual solve passes without ICP or a nonlinear placement."""

from types import MethodType, SimpleNamespace

import numpy as np
import pytest

from openflight.camera import impact_location as il, impact_placement as ip

INPUTS = ip._Inputs(5.0, 27.0, 3.0, 0.0, 0.0, 1740.0, 31.0, -8.0, 18.0, 20.0, 4.0, 0.5)
FRAMES = (14, 15)


def fit(index, toe, up, normal, accepted):
    return ip.FramePlacement(
        index,
        toe,
        up,
        normal,
        np.eye(2),
        {"toe": {"accepted": accepted, "samples": 34}, "sole": {"accepted": 38}},
        np.empty((0, 2)),
        np.empty((0, 2)),
        {},
    )


def observer(monkeypatch, *, transient_toe_shift=0.0, reacquire=False, support="lost"):
    placer = object.__new__(ip._Placer)
    placer.motion_sigma_rad = np.deg2rad(2.0)
    placer.shot = SimpleNamespace(frame_time_ms=lambda index: (index - 14) * 4.0)
    placer.shot.motion_ms = MethodType(il.PreparedShot.motion_ms, placer.shot)
    monkeypatch.setattr(placer, "contact_ms", lambda fraction: 4.0 * fraction)
    monkeypatch.setattr(
        placer, "frame", lambda index: SimpleNamespace(index=index, time_ms=placer._time(index))
    )
    monkeypatch.setattr(placer, "reanchor", lambda inputs, axes, normal, start: start[:2])
    calls = []
    lost_calls = 0

    def fitted(inputs, record, start, normal, velocity, *, coarse):
        nonlocal lost_calls
        calls.append(
            {"frame": record.index, "start": start, "normal": normal, "velocity": velocity.copy()}
        )
        if record.index == 14:
            return fit(14, 20.0, -5.0, normal, 0 if support == "both_missing" else 20)
        lost_calls += 1
        if support == "both_found":
            return fit(15, -8.0, 7.0, normal, 20)
        if support == "both_missing":
            return fit(15, -8.0, 7.0, normal, 0)
        # A transient candidate is found only on the first carry refit, then lost.
        # Its fitted coordinate is the controlled observation at the fitter boundary.
        if lost_calls == 2:
            return fit(15, start[0] - transient_toe_shift, 7.0, normal, 8 if reacquire else 0)
        return fit(15, start[0], 7.0, normal, 0)

    monkeypatch.setattr(placer, "fit_frame", fitted)
    return placer, calls


@pytest.mark.parametrize("transient_toe_shift", [3.0, 6.0])
def test_lost_toe_cannot_inherit_velocity_from_transient_reacquired_edge(
    monkeypatch, transient_toe_shift
):
    placer, calls = observer(monkeypatch, transient_toe_shift=transient_toe_shift, reacquire=True)
    solution = placer.solve(INPUTS, None, FRAMES, coarse=False)
    axes = ip.head_axes(INPUTS.face, INPUTS.loft, INPUTS.lie)
    moved = placer._motion_ms(15, 2.0) - placer._motion_ms(14, 2.0)
    expected = 20.0 - float(placer.velocity(INPUTS) @ axes[0]) * moved
    assert len(calls) == 3 * (ip.NORMAL_SPEED_PASSES + 1)
    assert solution.fits[15].edges["toe"]["accepted"] == 0
    assert solution.fits[15].toe_mm == pytest.approx(expected, abs=1e-10)
    assert solution.fits[14].toe_mm == 20.0
    initialization = solution.fits[15].edges["toe"]["carry_initialization"]
    assert initialization["motion_source"] == "supplied_club_direction"
    assert initialization["velocity_mm_per_ms"] == pytest.approx(placer.velocity(INPUTS), abs=1e-6)
    assert initialization["direction_sigma_deg"] == 2.0


def test_reacquired_toe_is_not_reported_as_final_carried_evidence(monkeypatch):
    placer, _calls = observer(monkeypatch, transient_toe_shift=3.0, reacquire=True)
    axes = ip.head_axes(INPUTS.face, INPUTS.loft, INPUTS.lie)
    prior = placer.velocity(INPUTS)
    # Consume the ordinary lost-edge fit so the carry invokes the reacquisition.
    lost = placer.fit_frame(INPUTS, placer.frame(15), (-8.0, 7.0), 1.0, prior, coarse=False)
    fitted = {14: fit(14, 20.0, -5.0, -1.0, 20), 15: lost}
    result = placer._carry_toe(INPUTS, fitted, FRAMES, axes, prior, 2.0)
    assert result[15].edges["toe"]["accepted"] == 8
    assert "carried_from_frame" not in result[15].edges["toe"]
    assert "carried_sigma_mm" not in result[15].edges["toe"]
    assert result[15].edges["toe"]["carry_initialization"]["from_frame"] == 14


@pytest.mark.parametrize("support", ["both_found", "both_missing"])
def test_no_single_missing_toe_keeps_observed_fits_without_carry(monkeypatch, support):
    placer, calls = observer(monkeypatch, support=support)
    solution = placer.solve(INPUTS, None, FRAMES, coarse=False)
    assert len(calls) == 2 * (ip.NORMAL_SPEED_PASSES + 1)
    assert solution.fits[14].toe_mm == 20.0
    assert solution.fits[15].toe_mm == -8.0
    assert all("carried_from_frame" not in row.edges["toe"] for row in solution.fits.values())
    assert all("carry_initialization" not in row.edges["toe"] for row in solution.fits.values())
    expected_normal = np.sqrt(
        INPUTS.speed**2 - solution.in_plane_velocity @ solution.in_plane_velocity
    )
    assert solution.normal_speed == pytest.approx(expected_normal)


def test_other_axis_fitted_motion_cannot_change_carry_sigma_but_still_supplies_refit_blur(
    monkeypatch,
):
    axes = ip.head_axes(INPUTS.face, INPUTS.loft, INPUTS.lie)
    results = []
    for up_rate in (0.0, 12.0):
        placer, calls = observer(monkeypatch)
        prior = placer.velocity(INPUTS)
        fitted_velocity = prior + up_rate * axes[1]
        fits = {14: fit(14, 20.0, -5.0, -1.0, 20), 15: fit(15, -8.0, 7.0, 1.0, 0)}
        result = placer._carry_toe(INPUTS, fits, FRAMES, axes, fitted_velocity, 2.0)
        moved = placer._motion_ms(15, 2.0) - placer._motion_ms(14, 2.0)
        assert result[15].edges["toe"]["carried_sigma_mm"] == pytest.approx(
            round(INPUTS.speed * moved * placer.motion_sigma_rad, 3)
        )
        assert calls[-1]["velocity"] == pytest.approx(fitted_velocity * 0.83)
        results.append(result[15])
    assert results[0].toe_mm == pytest.approx(results[1].toe_mm)
    assert (
        results[0].edges["toe"]["carried_sigma_mm"] == results[1].edges["toe"]["carried_sigma_mm"]
    )
