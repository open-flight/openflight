"""New boundary evidence obeys the existing bound raw-pixel contract."""

import copy
import hashlib

import numpy as np
import pytest

from openflight.camera.club_observations import observe_parts
from openflight.camera.club_sequence import ClubFrameIdentity, bind_observation


@pytest.mark.parametrize("point", [[70, 1], [-1, 1], [1.5, 2], [True, 2]])
def test_boundary_pixels_are_validated_by_authoritative_frame_binder(point):
    frame = np.full((60, 70), 80, np.uint8)
    evidence = observe_parts(
        frame,
        frame.astype(float),
        np.ones_like(frame),
        dict(anchor=[30, 30], axis=[0, 1], shaft_band_px=3, search_radius_px=20),
    )
    evidence["strong_boundary_points"] = [point]
    identity = ClubFrameIdentity(
        "a" * 64,
        8,
        hashlib.sha256(frame.tobytes()).hexdigest(),
        1000,
        298,
        "unknown",
        "raw",
        None,
        None,
        None,
        None,
    )
    before = copy.deepcopy(evidence)
    with pytest.raises(ValueError, match="pixel outside bound frame"):
        bind_observation(
            frame, evidence, identity, expected_identity=identity, background_frame_indices=range(8)
        )
    assert evidence == before
