"""Synthetic display coordinates and detected-versus-used shaft reporting."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import impact_location as il, impact_placement as ip


def overlay_fixture(flipped=False, offset=0.0):
    shot = SimpleNamespace(
        frames=np.zeros((1, 240, 300), np.uint8),
        ball=SimpleNamespace(x=180.0 + offset, y=140.0 + offset, diameter_px=4.0),
        plate_mm_per_px=1.0,
        window=(),
        flipped=flipped,
        contact=SimpleNamespace(last_rest_frame=0, contact_frame=None),
    )
    point = np.array([80.0, 100.0]) + offset
    fit = SimpleNamespace(
        diff=None,
        outline_px=np.array([point, point + [5, 0], point + [5, 5]]),
        sole_px=np.array([point, point + [5, 0]]),
        samples_px={"toe": (point[None, :], np.array([True]))},
        contact_point_px=point,
        face_centre_px=point,
    )
    placed = SimpleNamespace(frames={0: fit}, last_rest_frame=0, contact_frame=None)
    return shot, placed


@pytest.mark.parametrize("offset", [0.0, 0.25])
def test_every_overlay_primitive_uses_resized_pixel_centres(monkeypatch, offset):
    shot, placed = overlay_fixture(offset=offset)
    calls = []
    monkeypatch.setattr(
        ip.cv2,
        "polylines",
        lambda _im, points, *_a, **_k: calls.append(("line", points[0][0] / 16)),
    )
    monkeypatch.setattr(
        ip.cv2,
        "circle",
        lambda _im, point, *_a, **kw: calls.append(
            ("circle", np.array(point) / (16 if kw.get("shift") == 4 else 1))
        ),
    )
    monkeypatch.setattr(
        ip.cv2,
        "drawMarker",
        lambda _im, point, *_a, **_k: calls.append(("marker", np.array(point))),
    )
    ip.render_overlay(shot, placed, text="synthetic")
    assert [kind for kind, _ in calls] == ["circle", "line", "line", "circle", "marker", "circle"]
    expected = [(np.array([180, 140]) + offset) * 3 + 1] + [
        (np.array([80, 100]) + offset) * 3 + 1
    ] * 5
    expected[4] = np.round(expected[4])
    for (_, point), target in zip(calls, expected):
        np.testing.assert_array_equal(point, target)


@pytest.mark.parametrize("flipped", [False, True])
def test_overlay_sample_matches_pixel_centre_after_crop_and_flip(flipped):
    shot, placed = overlay_fixture(flipped)
    fit = placed.frames[0]
    fit.outline_px = np.zeros((0, 2))
    fit.sole_px = np.zeros((0, 2))
    fit.contact_point_px = fit.face_centre_px = None
    board = ip.render_overlay(shot, placed, text="synthetic")
    tile = board[22:, :-2]
    expected = np.array([(80 - 30) * 3 + 1, (100 - 30) * 3 + 1], dtype=float)
    if flipped:
        expected[0] = tile.shape[1] - 1 - expected[0]
    yy, xx = np.indices(tile.shape[:2])
    region = (abs(xx - expected[0]) < 6) & (abs(yy - expected[1]) < 6)
    weights = np.maximum(tile[:, :, 1].astype(float) - tile[:, :, 0], 0) * region
    observed = np.array([(xx * weights).sum(), (yy * weights).sum()]) / weights.sum()
    np.testing.assert_allclose(observed, expected, atol=0.12)


@pytest.mark.parametrize("kept", [(0, 0), (0, 3), (2, 3)])
def test_shaft_diagnostic_distinguishes_detected_lines_from_used_rows(monkeypatch, kept):
    from test_camera_impact_placement import place, prepare, render

    frames, ball = render(strike_u=8.0, strike_v=-11.0)
    shot = prepare(frames, ball)
    shot = replace(
        shot, contact=il.ContactEstimate("ok", "synthetic", last_rest_frame=14, contact_frame=15)
    )
    fits = {
        frame: ip.FramePlacement(
            frame=frame,
            toe_mm=8.0,
            up_mm=-11.0,
            normal_mm=0.0,
            covariance_mm2=np.eye(2),
            outline_px=np.zeros((0, 2)),
            sole_px=np.zeros((0, 2)),
            samples_px={},
            edges={
                "toe": {"accepted": 10},
                "sole": {"accepted": 10},
                "shaft": {
                    "found": True,
                    "rows": 8,
                    "rows_kept": count,
                    "weight": 1.0 if count else 0.0,
                },
            },
        )
        for frame, count in zip((14, 15), kept)
    }
    solution = ip._Solution((8.0, -11.0), fits, 20.0, np.zeros(3), "synthetic")
    monkeypatch.setattr(ip._Placer, "solve", lambda *_a, **_k: solution)
    monkeypatch.setattr(ip._Placer, "observed_shaft", lambda *_a: {"residual_px": 0.25})
    result = place(shot)
    assert result.status == "ok"
    diagnostic = result.diagnostics["shaft_constraint"]
    used = [frame for frame, count in zip((14, 15), kept) if count]
    assert diagnostic["status"] == ("fitted" if used else "detected_not_used")
    assert diagnostic["detected_frames"] == [14, 15]
    assert diagnostic["used_frames"] == used
    assert result.impact_offset_mm == 8.0
    assert result.impact_height_mm == -11.0
