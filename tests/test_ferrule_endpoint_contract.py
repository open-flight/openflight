"""A delivery search endpoint need not be the bright shaft's ferrule boundary."""

import numpy as np
import pytest
from test_ferrule_diagnostics import band_frame

from openflight.camera import club_diagnostics as diagnostic


def test_endpoint_past_band_keeps_independently_known_pixel_landmark():
    frame, axis = band_frame()
    frame = np.pad(frame, ((0, 50), (0, 0)), constant_values=80)
    axis["end_px"] = (50.0, 84.0)
    observed = diagnostic._ferrule_band(frame, axis)  # pylint: disable=protected-access
    assert observed["status"] == "conditional_image_candidate"
    assert observed["centre_px"] == pytest.approx((50.0, 49.5))
    assert observed["band_length_px"] == pytest.approx(8.0)
    assert observed["usable_point_px"] == observed["centre_px"]


def test_forward_band_does_not_use_far_upstream_background_as_shaft():
    original, axis = band_frame()
    frame = np.full((180, 110), 80, np.uint8)
    frame[35:145] = original
    axis["end_px"] = (50.0, 80.0)
    axis["support_pixels_px"] = [(50, y + 35) for _x, y in axis["support_pixels_px"]]
    observed = diagnostic._ferrule_band(frame, axis)  # pylint: disable=protected-access
    assert observed["centre_px"] == pytest.approx((50.0, 84.5))
    assert observed["upper_contrast_dn"] == 150.0
    assert observed["baseline_statistic"] == "local_upstream_12_sample_upper_quartile"


def test_irrelevant_requested_tail_clipping_does_not_remove_complete_band():
    frame, axis = band_frame()
    observed = diagnostic._ferrule_band(frame, axis)  # pylint: disable=protected-access
    assert observed["profile_clipped"] is True
    assert observed["requested_profile_along_px"] == list(range(-64, 33))
    assert min(observed["profile_along_px"]) > -64
    assert observed["usable_point_px"] == pytest.approx((50.0, 49.5))


def test_actually_clipped_band_never_becomes_usable_from_partial_profile():
    frame, axis = band_frame()
    observed = diagnostic._ferrule_band(frame[:50], axis)  # pylint: disable=protected-access
    assert observed["status"] == "unavailable"
    assert observed["reason"] == "band_context_clipped"
    assert observed["usable_point_px"] is None
