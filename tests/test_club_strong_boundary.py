"""Search masks must not manufacture current-image boundary evidence."""

import copy

import cv2
import numpy as np
import pytest

from openflight.camera.club_contours import contour_hypotheses
from openflight.camera.club_observations import observe_parts


@pytest.mark.parametrize("cut", ["radius", "part", "veto"])
def test_uniform_changed_image_has_no_current_edges_at_search_cuts(cut):
    frame = np.full((60, 70), 160, np.uint8)
    bg = np.full(frame.shape, 80, np.float32)
    geo = dict(
        anchor=[30, 30],
        axis=[0, 1],
        shaft_band_px=3,
        search_radius_px=20 if cut == "radius" else 100,
    )
    if cut == "veto":
        geo["ball_veto"] = [42, 35, 6]
    evidence = observe_parts(frame, bg, np.ones_like(bg), geo)
    result = contour_hypotheses(frame.shape, evidence, geo, abs(frame - bg))
    assert result["current_edge_points"] == []
    assert result["candidates"]
    assert result["selected_candidate"] is result["physical_pose"] is result["strike"] is None


@pytest.mark.parametrize("veto", [False, True])
def test_true_image_boundary_at_search_cut_survives(veto):
    frame = np.full((60, 70), 80, np.uint8)
    frame[30:, :] = 160
    bg = np.full(frame.shape, 80, np.float32)
    geo = dict(anchor=[30, 30], axis=[0, 1], shaft_band_px=3, search_radius_px=20)
    if veto:
        geo["ball_veto"] = [30, 24, 6]
    e = observe_parts(frame, bg, np.ones_like(bg), geo)
    r = contour_hypotheses(frame.shape, e, geo, abs(frame - bg))
    assert [50, 30] in r["current_edge_points"]
    if veto:
        assert [31, 30] in r["current_edge_points"]


def test_legacy_missing_boundary_retains_region_and_only_explicit_weak_edges():
    frame = np.full((60, 70), 160, np.uint8)
    bg = np.full(frame.shape, 80, np.float32)
    geo = dict(anchor=[30, 30], axis=[0, 1], shaft_band_px=3, search_radius_px=20)
    e = observe_parts(frame, bg, np.ones_like(bg), geo)
    e.pop("strong_boundary_points", None)
    e["weak_points"] = [dict(xy=[40, 35])]
    before = copy.deepcopy(e)
    r = contour_hypotheses(frame.shape, e, geo, abs(frame - bg))
    assert r["current_edge_points"] == [[40, 35]]
    assert r["strong_boundary_status"] == "strong_boundary_unavailable"
    assert r["candidates"]
    assert e == before


def test_producer_boundary_is_unmasked_then_restricted_without_input_mutation():
    frame = np.full((60, 70), 80, np.uint8)
    cv2.rectangle(frame, (20, 20), (55, 50), 160, -1)
    bg = np.full(frame.shape, 80, np.float32)
    var = np.ones_like(bg)
    geo = dict(anchor=[30, 30], axis=[0, 1], shaft_band_px=3, search_radius_px=20)
    copies = [a.copy() for a in (frame, bg, var)]
    e = observe_parts(frame, bg, var, geo)
    full = (abs(frame - bg) > 18).astype(np.uint8)
    raw_boundary = full & ~cv2.erode(full, np.ones((3, 3), np.uint8))
    assert e["strong_boundary_points"]
    for x, y in e["strong_boundary_points"]:
        assert raw_boundary[y, x]
        assert [x, y] in e["strong_points"]
    assert all(np.array_equal(a, b) for a, b in zip(copies, (frame, bg, var)))
