"""The full ball speed takes each shot's own ball's side offset (Part E's half of
``test_per_shot_ball_side``; the shot models are not imported outside Part E).

The setup's side offset was used for every shot. A shot that placed its ball now gives its
own; the setup's stands only for a shot that placed none.
"""

from __future__ import annotations

import pytest
from test_per_shot_ball_side import IWR_RIGHT_M, SETUP_SIDE_M, _setup_side, _solved, kiosk
from test_surface_height_wiring import _precise, _shot_seen

from openflight import full_speed, server, shot_models

__all__ = ["kiosk"]


def test_the_full_ball_speed_is_given_the_shot_s_own_ball_s_side(kiosk, monkeypatch):
    _setup_side(monkeypatch)
    shot = _solved(0.154, monkeypatch=monkeypatch)

    side, source = shot_models._tee_side_offset(shot)

    assert side == pytest.approx(0.154 - IWR_RIGHT_M, abs=5e-4)
    assert source == full_speed.SHOT_BALL_POINT_SOURCE


def test_a_shot_with_no_solve_keeps_the_setup_s_side(kiosk, monkeypatch):
    _setup_side(monkeypatch)
    _precise(monkeypatch)
    shot, _archive = _shot_seen(0.0254, right_m=0.154)
    server._solve_surface_height(shot, None)

    assert shot_models._tee_side_offset(shot) == (SETUP_SIDE_M, "setup")


def test_with_no_setup_side_and_no_ball_point_nothing_is_assumed(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, _archive = _shot_seen(0.0254, right_m=0.154)
    server._solve_surface_height(shot, None)

    assert shot_models._tee_side_offset(shot) == (None, None)


# The label: the ball point is as good as the range that placed it.


@pytest.mark.parametrize(
    ("range_label", "label"), [("measured", "measured"), ("estimated", "estimated")]
)
def test_the_side_offset_is_labelled_by_the_range_that_placed_the_ball(
    kiosk, monkeypatch, range_label, label
):
    shot = _solved(0.154, label=range_label, monkeypatch=monkeypatch)

    assert shot_models._tee_side_offset_label(shot, full_speed.SHOT_BALL_POINT_SOURCE) == label


def test_other_side_offset_labels_are_as_they_were(kiosk, monkeypatch):
    shot = _solved(0.154, monkeypatch=monkeypatch)

    assert shot_models._tee_side_offset_label(shot, "setup") == "measured"
    assert shot_models._tee_side_offset_label(shot, full_speed.CAMERA_SIDE_OFFSET_SOURCE) == (
        "experimental"
    )
    assert shot_models._tee_side_offset_label(shot, None) is None


def test_a_ball_point_adds_no_weakness_beyond_its_range_s_own():
    # the range's own label is already counted against the full speed (tee_range_label)
    weak = full_speed._weak_inputs(
        (),
        tee_range_source="iwr_post_impact",
        tee_range_label="measured",
        tee_side_offset_source=full_speed.SHOT_BALL_POINT_SOURCE,
    )

    assert weak == []
