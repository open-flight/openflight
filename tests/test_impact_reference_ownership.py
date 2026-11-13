"""A late background must not manufacture independent club edges."""

from types import SimpleNamespace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from openflight.camera import impact_location as il, impact_placement as ip  # noqa: E402


def scene(
    *, blur=False, shift=0, club=False, late_patch=None, unstable=False, short=False, texture=False
):
    quiet = np.full((100, 120), 55, np.float32)
    if texture:
        yy, xx = np.indices(quiet.shape)
        quiet += (5 * np.sin(xx / 9) + 3 * np.cos(yy / 7)).astype(np.float32)
    old_ball = np.zeros_like(quiet)
    cv2.circle(old_ball, (75, 60), 8, 170, -1)
    if blur:
        old_ball = cv2.GaussianBlur(old_ball, (0, 0), 2.0)
    background = np.clip(quiet + old_ball, 0, 255).astype(np.uint8)
    current = quiet.copy()
    cv2.circle(current, (75, 25), 8, 225, -1)
    if club:
        current[55:71, 60:90] = 35
    late = quiet + shift
    if late_patch is not None:
        x0, x1, y0, y1 = late_patch
        late[y0:y1, x0:x1] = 35
    tail = np.repeat(late[None, :, :], 18, axis=0)
    if unstable:
        tail[1::2] += 20
    frames = np.concatenate([background[None], current[None], tail]).astype(np.uint8)
    placer = ip._Placer.__new__(ip._Placer)
    placer.shot = SimpleNamespace(
        frames=frames[:2] if short else frames,
        ball=il.RestingBall(75.0, 60.0, 16.0),
        frame_time_ms=float,
    )
    placer.background = background.astype(np.float32)
    placer.noise = 0.0
    placer.floor = ip.MIN_EDGE_CONTRAST_DN
    placer.last_rest = 0
    placer._frames = {}
    placer.after_background, placer.after_background_source = placer._post_departure_background()
    return placer


def toe(placer, x=88.0):
    record = placer.frame(1)
    points = np.array([[x, 60.0], [x, 63.0], [x, 66.0]])
    normals = np.tile([1.0, 0.0], (3, 1))
    shift, _peak, accepted = placer.locate_edges(record, points, normals, np.full(3, 2.0))
    return points + shift[:, None] * normals, accepted


@pytest.mark.parametrize("options", [{}, {"blur": True}, {"shift": 20}])
def test_vacated_ball_and_reference_offset_supply_no_club_edges(options):
    _hits, accepted = toe(scene(**options))
    assert not accepted.any()


@pytest.mark.parametrize("shift", [0, 20])
def test_dark_club_over_vacated_ball_keeps_its_true_toe(shift):
    hits, accepted = toe(scene(club=True, shift=shift))
    assert accepted.all()
    assert hits[:, 0] == pytest.approx(89.5, abs=0.25)


@pytest.mark.parametrize("shift", [0, 20])
@pytest.mark.parametrize("texture", [False, True])
def test_true_toe_inside_vacated_ball_disk_remains_observable(shift, texture):
    placer = scene(club=True, shift=shift, texture=texture)
    placer.shot.frames[1, 55:71, 82:90] = placer.shot.frames[-1, 55:71, 82:90] - shift
    hits, accepted = toe(placer, x=80.0)
    assert accepted.all()
    assert hits[:, 0] == pytest.approx(81.5, abs=0.25)


def test_static_spatially_changed_stripe_does_not_supply_edges():
    placer = scene()
    placer.background[:, 87:91] = 100
    placer.shot.frames[0, :, 87:91] = 100
    placer.shot.frames[1, :, 87:91] = 100
    placer.shot.frames[2:, :, 90:94] = 100
    placer.after_background, placer.after_background_source = placer._post_departure_background()
    _hits, accepted = toe(placer)
    assert not accepted.any()


def test_late_head_outside_old_ball_is_not_admitted_as_a_toe():
    _hits, accepted = toe(scene(late_patch=(60, 90, 55, 71)))
    assert not accepted.any()


def test_invalid_local_patch_does_not_create_a_coarse_object():
    placer = scene(late_patch=(95, 112, 55, 75))
    record = placer.frame(1)
    assert np.isnan(record.diff[60:70, 100:108]).all()
    assert np.max(placer.coarse_image(record)) == 0.0


def test_real_club_near_invalid_late_patch_remains_observable():
    placer = scene(club=True, late_patch=(99, 112, 55, 75))
    hits, accepted = toe(placer)
    assert accepted.all()
    assert hits[:, 0] == pytest.approx(89.5, abs=0.25)
    assert np.isnan(placer.frame(1).diff[60:70, 103:108]).all()


def test_local_temporally_moving_late_patch_is_invalid_without_losing_quiet_roi():
    placer = scene()
    placer.shot.frames[-4::2, 55:75, 95:112] = 35
    placer.after_background, placer.after_background_source = placer._post_departure_background()
    assert placer.after_background is not None
    assert placer.after_background_valid[40, 40]
    record = placer.frame(1)
    assert np.isnan(record.diff[60:70, 100:108]).all()
    assert np.max(placer.coarse_image(record)) == 0.0


@pytest.mark.parametrize("edge,point", [(81.5, 80.0), (89.5, 88.0)])
def test_median_supported_by_three_quiet_frames_survives_one_late_occluder(edge, point):
    placer = scene(club=True)
    placer.shot.frames[1, 55:71, int(edge + 0.5) : 90] = 55
    placer.shot.frames[-4, 55:71, 60:90] = 35
    placer.after_background, placer.after_background_source = placer._post_departure_background()
    hits, accepted = toe(placer, x=point)
    assert accepted.all()
    assert hits[:, 0] == pytest.approx(edge, abs=0.25)


def test_precontact_difference_is_unchanged():
    placer = scene(shift=20, club=True)
    expected = abs(placer.shot.frames[0].astype(np.float32) - placer.background)
    assert np.array_equal(placer.frame(0).diff, expected)
    assert placer.frame(0).masked == "none"


@pytest.mark.parametrize("options", [{"short": True}, {"unstable": True}])
def test_missing_or_unstable_late_reference_uses_existing_mask_fallback(options):
    placer = scene(**options)
    assert placer.after_background is None
    assert np.isnan(placer.frame(1).diff[placer._ball_disk()]).all()


def test_no_static_offset_support_refuses_late_reference():
    placer = scene()
    placer.shot.ball = il.RestingBall(75.0, 60.0, 1000.0)
    reference, reason = placer._post_departure_background()
    assert reference is None
    assert "static" in reason
