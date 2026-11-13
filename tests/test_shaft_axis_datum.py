"""Measured shaft geometry must not inherit the head's heel-corner datum."""

from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import club_delivery as cd, impact_placement as ip


def anchor(corner, *, axis=True):
    return cd._HeadAnchor(
        point_px=np.array(corner, dtype=float),
        direction_px=np.array([0.0, 1.0]),
        step_px=2.0,
        thickness_px=3.0,
        shaft_top_px=np.array([20.0, 0.0]),
        shaft_residual_px=0.25,
        axis_point_px=np.array([20.0, 30.0]) if axis else None,
        corner_status="heel_sole_corner" if axis else "axis_sole_point",
    )


@pytest.mark.parametrize("corner", [(27.0, 35.0), (11.0, 34.0)])
def test_measured_shaft_line_keeps_axis_when_head_corner_moves(monkeypatch, corner):
    measured = anchor(corner)
    monkeypatch.setattr(cd, "_clubhead_anchor", lambda *_args: (measured, None))
    placer = ip._Placer.__new__(ip._Placer)
    placer._shafts = {}
    placer.background = np.zeros((40, 40), np.float32)
    placer.shot = SimpleNamespace(frames=np.zeros((1, 40, 40), np.uint8), ball=None)
    line = placer.observed_shaft(0)
    assert line["point_px"] == pytest.approx([20.0, 30.0])
    assert float((line["top_px"] - line["point_px"]) @ line["normal_px"]) == pytest.approx(0)
    assert measured.hosel_points()[0] == pytest.approx(corner)


@pytest.mark.parametrize(
    "corner,axis", [((27.0, 35.0), True), ((11.0, 34.0), True), ((20.0, 30.0), False)]
)
def test_contact_shaft_inclination_keeps_axis_when_head_corner_moves(monkeypatch, corner, axis):
    measured = anchor(corner, axis=axis)
    monkeypatch.setattr(cd, "_clubhead_anchor", lambda *_args: (measured, None))
    monkeypatch.setattr(
        cd,
        "_pixels_to_world",
        lambda points, _depth, **_kwargs: np.column_stack(
            [points[:, 0], -points[:, 1], np.zeros(len(points))]
        ),
    )
    result = cd._shaft_at_contact(
        np.zeros((2, 40, 40), np.uint8),
        np.zeros((40, 40), np.uint8),
        None,
        np.array([0.0, 1.0]),
        0,
        0.5,
        range_at=lambda _time: 1.0,
        geometry=None,
    )
    assert result["status"] == "measured"
    assert result["inclination_deg"] == pytest.approx(90.0)
    assert result["per_frame_deg"] == pytest.approx({"0": 90.0, "1": 90.0})
    assert measured.hosel_points()[0] == pytest.approx(corner)


def test_legacy_unmoved_axis_point_remains_valid(monkeypatch):
    measured = anchor((20.0, 30.0), axis=False)
    monkeypatch.setattr(cd, "_clubhead_anchor", lambda *_args: (measured, None))
    placer = ip._Placer.__new__(ip._Placer)
    placer._shafts = {}
    placer.background = np.zeros((40, 40), np.float32)
    placer.shot = SimpleNamespace(frames=np.zeros((1, 40, 40), np.uint8), ball=None)
    assert placer.observed_shaft(0)["point_px"] == pytest.approx([20.0, 30.0])
    assert measured.hosel_points()[0] == pytest.approx([20.0, 30.0])


def test_measured_axis_correspondence_survives_robust_gate(monkeypatch):
    measured = anchor((27.0, 35.0))
    monkeypatch.setattr(cd, "_clubhead_anchor", lambda *_args: (measured, None))
    placer = ip._Placer.__new__(ip._Placer)
    placer._shafts = {}
    placer.background = np.zeros((40, 40), np.float32)
    placer.shot = SimpleNamespace(frames=np.zeros((1, 40, 40), np.uint8), ball=None)
    placer.shaft_enabled = True
    placer.focal = 1000.0
    placer.project = lambda points, _rotation: points[:, :2]
    placer.shaft_points = lambda *_args: np.column_stack(
        [np.full(8, 20.0), np.linspace(30.0, 0.0, 8), np.full(8, 1000.0)]
    )
    _jacobian, residuals, error = placer.shaft_rows(
        SimpleNamespace(shaft_shift_px=0.0), np.eye(3), np.array([0.0, 0.0, 1000.0]), np.eye(3), 0
    )
    assert residuals == pytest.approx(np.zeros(8))
    assert np.count_nonzero(np.abs(residuals) < ip.TUKEY_C * error) == 8
