"""Actual placement budgets with controlled solve observations, no image optimizer."""

from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import impact_location as il, impact_placement as ip


def placement(monkeypatch, *, lost_frame=None, carried_toe=False, nominal_sole=8):
    shot = il.PreparedShot(
        frames=np.zeros((2, 2, 2), dtype=np.uint8),
        ball=SimpleNamespace(),
        fps=250.0,
        camera=SimpleNamespace(focal_px=1000.0, source="observer"),
        handedness="right",
        flipped=False,
        roi_origin=(0, 0),
        full_size=(2, 2),
        contact=il.ContactEstimate("ok", "ok", last_rest_frame=0, contact_frame=1),
        contact_fraction=0.5,
        contact_fraction_source="given",
        club_speed_mps=31.0,
        club_speed_source="given",
        ball_range_mm=1800.0,
        ball_range_source="given",
        club="7-iron",
    )
    observed = []

    class Placer:
        def __init__(self, *_args, **_kwargs):
            pass

        def solve(self, inputs, _starts, frames, *, coarse):
            fits = {}
            for frame in frames:
                sole = nominal_sole
                if not coarse and inputs.face > 0.0 and frame == lost_frame:
                    sole = 0
                toe = {"accepted": 8}
                if carried_toe and frame == 1:
                    toe = {"accepted": 0, "carried_from_frame": 0, "carried_sigma_mm": 1.0}
                fits[frame] = ip.FramePlacement(
                    frame,
                    0.0,
                    0.0,
                    0.0,
                    np.eye(2),
                    {"toe": toe, "sole": {"accepted": sole}},
                    np.empty((0, 2)),
                    np.empty((0, 2)),
                    {},
                )
            # A locked perturbed axis can return a very small numeric sensitivity.
            strike = (inputs.face * 0.001, inputs.face * 0.001)
            observed.append((coarse, inputs.face, fits, strike))
            return ip._Solution(strike, fits, 25.0, np.zeros(3), "observer")

        @staticmethod
        def frame(index):
            return SimpleNamespace(time_ms=index * 4.0, masked=False)

        @staticmethod
        def weights(*_args):
            return (0.5, 0.5)

        @staticmethod
        def contact_ms(fraction):
            return fraction * 4.0

    monkeypatch.setattr(ip, "_Placer", Placer)
    monkeypatch.setattr(ip, "_mark_contact", lambda *_args: None)
    monkeypatch.setattr(ip, "_scene_checks", lambda *_args: None)
    orientation = ip.Orientation(
        il.Labelled(0.0, 1.0, "observer"),
        il.Labelled(27.0, 0.0, "observer"),
        il.Labelled(0.0, 0.0, "observer"),
    )
    result = ip.place_impact(
        shot,
        orientation,
        scene=ip.SceneHeights(il.Labelled(95.0, 2.0, "observer")),
        shaft_constraint=False,
    )
    return result, observed


@pytest.mark.parametrize("lost_frame", [0, 1])
def test_perturbation_losing_an_admitted_sole_does_not_report_tiny_finite_sigma(
    monkeypatch, lost_frame
):
    result, observed = placement(monkeypatch, lost_frame=lost_frame)
    assert any(
        not coarse
        and face == 1.0
        and fits[lost_frame].edges["sole"]["accepted"] == 0
        and strike == (0.001, 0.001)
        for coarse, face, fits, strike in observed
    )
    assert result.status == result.height_status == "ok"
    assert result.impact_offset_mm == result.impact_height_mm == 0.0
    assert result.frames[lost_frame].edges["sole"]["accepted"] == 8
    assert result.impact_offset_sigma_mm is None
    assert result.impact_height_sigma_mm is None
    assert result.diagnostics["height_uncertainty_budget_mm"]["face_angle_mm"] is None
    assert result.diagnostics["offset_uncertainty_budget_mm"]["face_angle_mm"] is None
    assert result.diagnostics["uncertainty_budget_status"] == "incomplete"
    assert result.diagnostics["refused_uncertainty_perturbations"] == [
        {
            "inputs": {"face": 1.0},
            "reason": f"sole_edge_lost_on_uncertainty_frame_{lost_frame}_0_samples",
        }
    ]


@pytest.mark.parametrize("carried_toe", [False, True])
def test_stable_sole_support_preserves_finite_budget_and_existing_toe_carry(
    monkeypatch, carried_toe
):
    result, _ = placement(monkeypatch, carried_toe=carried_toe)
    assert result.status == result.height_status == "ok"
    assert result.diagnostics["uncertainty_budget_status"] == "complete"
    assert result.diagnostics["height_uncertainty_budget_mm"]["face_angle_mm"] == 0.001
    assert result.impact_offset_sigma_mm is not None
    assert result.impact_height_sigma_mm is not None
    assert ("toe_carried_mm" in result.diagnostics["offset_uncertainty_budget_mm"]) == carried_toe


def test_nominal_missing_sole_is_not_reclassified_as_new_perturbation_loss(monkeypatch):
    result, _ = placement(monkeypatch, nominal_sole=0)
    assert result.status == "ok"
    assert result.height_status == "rejected"
    assert result.height_reason.startswith("sole_edge_not_found_on_frame_0")
    assert result.diagnostics["uncertainty_budget_status"] == "complete"
