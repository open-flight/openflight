"""D-plane-constrained impact placement on synthetic 3-D renders with a known pose and strike.

The renderer is written apart from the module: a level pinhole camera 95 mm above the
hitting surface looks downrange; the ball rests on the surface 1.74 m ahead; the
population-average iron (club_outline_reference.json, a thin face plate plus its sole
strip) is placed so its face is tangent to the ball at contact with the ball touching
the face at a chosen strike point, and moves along a straight club path at club speed,
slowed by 17 % after contact. Its straight line runs the way the Oct 27 clip's head runs in
the camera's frame across its bracket (right and down: 18 deg across, 8 deg down). Frames
are exposures starting at their timestamps. Every number the module reads has a
closed-form truth here.

The contact frame is the renderer's own (``find_contact`` is replaced for these tests):
a centred iron strike hides the resting ball's cap behind the topline on the last rest
frame, and impact_location's witnesses, tested in their own file, then call contact a
frame early. The placement is what is tested here.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from openflight.camera import (  # noqa: E402
    ball_launch_fallback,
    impact_location as il,
    impact_placement as ip,
    impact_session as session,
)
from openflight.collision_model import Metric  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from impact_angle_fixtures import bind_test_angles  # noqa: E402
from impact_range_fixtures import bind_test_range  # noqa: E402

WIDTH, HEIGHT = 640, 400
FOCAL = 1000.0
LENS_HEIGHT_MM = 95.0
BALL_RANGE_MM = 1740.0
BALL_X_MM = -50.0
FPS = 276.48
EXPOSURE_MS = 0.3
CLUB_SPEED = 31.0  # m/s, i.e. mm per ms
PATH_DEG, ATTACK_DEG = 18.0, -8.0
BALL_SPEED = 45.0
LAUNCH_DEG = 18.0
# Contact in frames: midway between the end of frame 14's exposure and the end of frame
# 15's, the middle of the window the ball's departure leaves open (the module's prior).
CONTACT_TIME = 14.5 + EXPOSURE_MS * FPS / 1000.0
HEAD_SHOWN_MS = 12.5
CAMERA_DIR = Path(il.__file__).parent
OUTLINE = np.array(
    json.loads((CAMERA_DIR / "club_outline_reference.json").read_text(encoding="utf-8"))[
        "categories"
    ]["iron"]["head_outline_uv_mm"],
    dtype=float,
)
REFERENCE = json.loads((CAMERA_DIR / "face_centre_reference.json").read_text(encoding="utf-8"))
IRON = REFERENCE["categories"]["iron"]
SOLE_WIDTH_MM = il.CATEGORY_PRIORS["iron"]["sole_width"][0]
BOUNCE_DEG = il.CATEGORY_PRIORS["iron"]["effective_bounce"][0]
CENTRE = ((WIDTH - 1) / 2.0, (HEIGHT - 1) / 2.0)


def axes(face_deg: float, loft_deg: float, lie_deg: float):
    """(toe-ward along the score lines, up the face, face normal) in the camera's level frame.

    x image right (toward the toe of a right-handed club), y DOWN, z downrange. Square and
    flat, the score lines run along x, the face looks along z. Loft tilts the normal up
    (its y goes negative) and leans the face's top back toward the camera. An open face
    (+) turns the normal toward +x, so the toe trails (comes back toward the camera).
    Toe-up lie (+) raises the toe end of the score lines.
    """
    f, lo, li = (math.radians(v) for v in (face_deg, loft_deg, lie_deg))
    normal = np.array([math.sin(f) * math.cos(lo), -math.sin(lo), math.cos(f) * math.cos(lo)])
    toe = np.array([math.cos(f), 0.0, -math.sin(f)])
    up = np.array([-math.sin(f) * math.sin(lo), -math.cos(lo), -math.cos(f) * math.sin(lo)])
    toe, up = math.cos(li) * toe + math.sin(li) * up, -math.sin(li) * toe + math.cos(li) * up
    return toe, up, normal


SUPERSAMPLE = 4  # OpenCV fills every pixel its edge touches: drawn 4x finer, 1/8 px of that


def _fine(pixel):
    """A pixel coordinate on the supersampled canvas (pixel centres on integers on both)."""
    return (np.asarray(pixel, dtype=float) + 0.5) * SUPERSAMPLE - 0.5


def _project(point):
    return CENTRE[0] + FOCAL * point[0] / point[2], CENTRE[1] + FOCAL * point[1] / point[2]


def _outward_down_edges(outline: np.ndarray) -> list[int]:
    """Indices i whose edge i -> i+1 faces down the face (the leading edge, under the sole)."""
    area = 0.5 * float(
        np.sum(
            outline[:, 0] * np.roll(outline[:, 1], -1) - np.roll(outline[:, 0], -1) * outline[:, 1]
        )
    )
    edges = []
    for i in range(len(outline)):
        du, dv = outline[(i + 1) % len(outline)] - outline[i]
        nu, nv = (dv, -du) if area > 0 else (-dv, du)
        if nv < -0.5 * math.hypot(nu, nv):
            edges.append(i)
    return edges


SOLE_EDGES = _outward_down_edges(OUTLINE)


def ball_centre():
    return np.array([BALL_X_MM, LENS_HEIGHT_MM - il.BALL_RADIUS_MM, BALL_RANGE_MM])


def render(  # pylint: disable=too-many-locals,too-many-arguments
    *,
    strike_u: float,
    strike_v: float,
    face: float = 0.0,
    loft: float = 27.0,
    lie: float = 0.0,
    frames: int = 22,
    hollow: bool = False,
    show_head: bool = True,
    subframes: int = 4,
    model_shaft: bool = False,
    sole_scale: float = 1.0,
    frame_starts_ms=None,
    frame_exposures_ms=None,
    contact_time_ms=None,
    camera_rotation=None,
    left_handed=False,
    path_deg=None,
    post_in_plane_factor=None,
):
    """Frames of one right-handed swing and the resting ball (saved orientation, unmirrored)."""

    def camera_point(point):
        if camera_rotation is None and not left_handed:
            return point
        point = np.asarray(point, dtype=float)
        if left_handed:
            point = point * [-1.0, 1.0, 1.0]
        return point if camera_rotation is None else np.asarray(camera_rotation) @ point

    def project(point):
        return _project(camera_point(point))

    rng = np.random.default_rng(11)
    rows = np.arange(HEIGHT, dtype=float)[:, None]
    texture = cv2.GaussianBlur(rng.normal(0.0, 12.0, (HEIGHT, WIDTH)), (0, 0), 3.0)
    background = 55.0 + 25.0 * rows / HEIGHT + texture + np.zeros((HEIGHT, WIDTH))
    background[214:222] += 25.0
    toe, up, normal = axes(face, loft, lie)
    ball = ball_centre()
    contact_point = ball - il.BALL_RADIUS_MM * normal
    face_centre = contact_point - strike_u * toe - strike_v * up
    f, a = math.radians(PATH_DEG if path_deg is None else path_deg), math.radians(ATTACK_DEG)
    velocity = CLUB_SPEED * np.array(
        [math.sin(f) * math.cos(a), -math.sin(a), math.cos(f) * math.cos(a)]
    )
    back = -np.array([normal[0], 0.0, normal[2]]) / math.hypot(normal[0], normal[2])
    sole = (
        sole_scale
        * SOLE_WIDTH_MM
        * (
            math.cos(math.radians(BOUNCE_DEG)) * back
            + math.sin(math.radians(BOUNCE_DEG)) * np.array([0.0, 1.0, 0.0])
        )
    )
    shaft_base = np.array([-36.0, -10.0])
    lie_static = math.radians(62.3)
    shaft_dir = np.array([-math.cos(lie_static), math.sin(lie_static)])
    # the placement's model shaft (C14): from the hosel cut, in the toe/vertical plane
    vertical = math.cos(math.radians(loft)) * up + math.sin(math.radians(loft)) * normal
    model_dir = -math.cos(lie_static) * toe + math.sin(lie_static) * vertical
    contact_ms = CONTACT_TIME * 1000.0 / FPS if contact_time_ms is None else contact_time_ms
    clip = np.empty((frames, HEIGHT, WIDTH), dtype=np.uint8)
    offsets = np.linspace(0.0, EXPOSURE_MS, subframes) if subframes > 1 else [EXPOSURE_MS / 2]
    for index in range(frames):
        if frame_exposures_ms is not None:
            offsets = (
                np.linspace(0.0, frame_exposures_ms[index], subframes)
                if subframes > 1
                else [frame_exposures_ms[index] / 2]
            )
        stack = []
        for offset in offsets:
            start_ms = index * 1000.0 / FPS if frame_starts_ms is None else frame_starts_ms[index]
            elapsed = start_ms + offset - contact_ms
            image = np.repeat(np.repeat(background, SUPERSAMPLE, axis=0), SUPERSAMPLE, axis=1)
            layers = []
            if ball_moves_after(elapsed):
                travel = BALL_SPEED * elapsed
                launch = math.radians(LAUNCH_DEG)
                where = ball + travel * np.array([0.0, -math.sin(launch), math.cos(launch)])
            else:
                where = ball
            layers.append(("ball", camera_point(where)[2], where))
            if show_head and abs(elapsed) <= HEAD_SHOWN_MS:
                moved = (
                    velocity * elapsed * (1.0 if elapsed <= 0 else il.POST_IMPACT_SPEED_FRACTION)
                )
                if elapsed > 0 and post_in_plane_factor is not None:
                    in_plane = velocity - float(velocity @ normal) * normal
                    moved += (
                        in_plane * elapsed * (post_in_plane_factor - il.POST_IMPACT_SPEED_FRACTION)
                    )
                centre = face_centre + moved
                layers.append(("head", camera_point(centre)[2], centre))
            for kind, _depth, where in sorted(layers, key=lambda item: -item[1]):
                if kind == "ball":
                    x, y = _fine(project(where))
                    radius = FOCAL * il.BALL_RADIUS_MM / camera_point(where)[2] * SUPERSAMPLE
                    cv2.circle(
                        image,
                        (round(x * 16), round(y * 16)),
                        round(radius * 16),
                        225.0,
                        -1,
                        shift=4,
                    )
                    continue
                points = [where + u * toe + v * up for u, v in OUTLINE]
                pixels = np.array([project(p) for p in points])
                sole_quads = [
                    np.array(
                        [
                            project(points[i]),
                            project(points[(i + 1) % len(points)]),
                            project(points[(i + 1) % len(points)] + sole),
                            project(points[i] + sole),
                        ]
                    )
                    for i in SOLE_EDGES
                ]
                fixed = lambda p: np.round(_fine(p) * 16).astype(np.int32)  # noqa: E731
                under = image.copy()
                cv2.fillPoly(image, [fixed(pixels)], 140.0 if hollow else 35.0, shift=4)
                cv2.fillPoly(
                    image, [fixed(q) for q in sole_quads], 140.0 if hollow else 35.0, shift=4
                )
                if hollow:  # a 3 px rim inside the outline; what is behind shows through
                    face = np.zeros(image.shape, np.uint8)
                    cv2.fillPoly(face, [fixed(pixels)], 1, shift=4)
                    sole_area = np.zeros(image.shape, np.uint8)
                    cv2.fillPoly(sole_area, [fixed(q) for q in sole_quads], 1, shift=4)
                    rim = 2 * 3 * SUPERSAMPLE + 1
                    inner = cv2.erode(face, np.ones((rim, rim), np.uint8)) & (1 - sole_area)
                    image[inner > 0] = under[inner > 0]
                if model_shaft:
                    foot = ip.hosel_axis_foot(OUTLINE)
                    base = where + foot[0] * toe + foot[1] * up
                    tip = base + 300.0 * model_dir
                else:
                    base = where + shaft_base[0] * toe + shaft_base[1] * up
                    tip = base + 300.0 * (shaft_dir[0] * toe + shaft_dir[1] * up)
                p0, p1 = _fine(project(base)), _fine(project(tip))
                cv2.line(
                    image,
                    (round(p0[0] * 16), round(p0[1] * 16)),
                    (round(p1[0] * 16), round(p1[1] * 16)),
                    150.0,
                    4 * SUPERSAMPLE,
                    shift=4,
                )
            stack.append(image.reshape(HEIGHT, SUPERSAMPLE, WIDTH, SUPERSAMPLE).mean(axis=(1, 3)))
        frame = np.mean(stack, axis=0) + rng.normal(0.0, 1.5, background.shape)
        clip[index] = np.clip(frame, 0, 255).astype(np.uint8)
    bx, by = project(ball)
    return clip, il.RestingBall(bx, by, 2.0 * FOCAL * il.BALL_RADIUS_MM / camera_point(ball)[2])


@pytest.fixture(autouse=True)
def renderer_contact(monkeypatch):
    """Contact between frames 14 and 15, as rendered (see the module docstring)."""

    def truth(frames, _ball):
        return il.ContactEstimate(
            "ok",
            "ok",
            contact_frame=int(CONTACT_TIME) + 1,
            last_rest_frame=int(CONTACT_TIME),
            source="synthetic_renderer",
            reference_frames=8,
        )

    monkeypatch.setattr(il, "find_contact", truth)


def ball_moves_after(elapsed_ms: float) -> bool:
    return elapsed_ms > 0.0


def prepare(frames, ball, **kwargs):
    kwargs.setdefault("fps", FPS)
    kwargs.setdefault("camera", il.ImpactCamera(FOCAL, CENTRE, "synthetic"))
    kwargs.setdefault("club_speed_mps", CLUB_SPEED)
    kwargs.setdefault("ball_range_mm", BALL_RANGE_MM)
    kwargs.setdefault("ball_range_sigma_mm", 30.0)
    kwargs.setdefault("exposure_us", EXPOSURE_MS * 1000.0)
    kwargs.setdefault("club", "7-iron")
    return il.prepare_shot(frames, ball, **kwargs)


def orientation(face=0.0, loft=27.0, lie=0.0, *, sigma=1.0):
    return ip.Orientation(
        face_angle=il.Labelled(face, sigma, "given"),
        dynamic_loft=il.Labelled(loft, sigma, "given"),
        lie=il.Labelled(lie, sigma, "given"),
    )


SCENE = ip.SceneHeights(lens_height=il.Labelled(LENS_HEIGHT_MM, 2.0, "synthetic"))


def place(shot, given=None, **kwargs):
    kwargs.setdefault("scene", SCENE)
    return ip.place_impact(shot, given or orientation(), **kwargs)


# --- the club model and its conventions ----------------------------------------------


def test_the_club_model_is_the_population_average_outline_about_the_reference_centre():
    model = ip.ClubModel.for_club("7-iron")
    assert model.category == "iron"
    toe = float(model.outline_uv[:, 0].max())
    lowest = float(model.outline_uv[:, 1].min())
    assert toe == pytest.approx(IRON["centre_from_toe_mm"], abs=0.1)
    assert lowest == pytest.approx(-IRON["centre_above_leading_edge_mm"], abs=0.1)
    assert model.centre_from_toe.sigma == IRON["centre_from_toe_sigma_mm"]
    assert model.centre_height.sigma == IRON["centre_above_leading_edge_sigma_mm"]
    assert model.sole_width.value == SOLE_WIDTH_MM
    assert {"toe", "sole", "topline"} <= set(model.parts)
    assert ip.ClubModel.for_club("sw").category == "wedge"
    assert ip.ClubModel.for_club("driver") is None
    unknown = ip.ClubModel.for_club("unknown")
    assert (
        unknown.category == "iron" and unknown.centre_from_toe.sigma > model.centre_from_toe.sigma
    )


def test_the_head_axes_follow_the_face_angle_loft_and_lie_conventions():
    for face, loft, lie in [(0, 0, 0), (5, 27, 0), (-3, 20, 4), (2, 34, -3)]:
        got = ip.head_axes(face, loft, lie)
        for mine, theirs in zip(got, axes(face, loft, lie)):
            np.testing.assert_allclose(mine, theirs, atol=1e-12)
    toe, _up, normal = ip.head_axes(5.0, 27.0, 0.0)
    assert normal[0] > 0 and toe[2] < 0  # open: points right, toe trails
    _toe, up, normal = ip.head_axes(0.0, 27.0, 0.0)
    assert normal[1] < 0 and up[2] < 0  # loft: normal up, top of the face leans back
    toe, _up, _normal = ip.head_axes(0.0, 27.0, 4.0)
    assert toe[1] < 0  # toe up


def test_the_contact_constraint_puts_the_face_tangent_to_the_ball():
    ball = ball_centre()
    pose = ip.contact_pose(ball, ip.head_axes(3.0, 27.0, 2.0), strike_mm=(9.0, -7.0))
    toe, up, normal = ip.head_axes(3.0, 27.0, 2.0)
    assert float(np.dot(ball - pose.contact_point, normal)) == pytest.approx(il.BALL_RADIUS_MM)
    assert float(np.dot(pose.contact_point - pose.face_centre, normal)) == pytest.approx(
        0.0, abs=1e-9
    )
    offset = pose.contact_point - pose.face_centre
    assert float(np.dot(offset, toe)) == pytest.approx(9.0)
    assert float(np.dot(offset, up)) == pytest.approx(-7.0)


# --- recovery ----------------------------------------------------------------------


CASES = [
    # strike u (+ toe), strike v (+ up), face, loft, lie
    (0.0, -10.0, 0.0, 27.0, 0.0),
    (12.0, -14.0, 0.0, 27.0, 0.0),
    (-15.0, -6.0, 0.0, 27.0, 0.0),
    (6.0, -12.0, 4.0, 27.0, 0.0),
    (6.0, -12.0, -4.0, 27.0, 0.0),
    (-5.0, -15.0, 0.0, 20.0, 0.0),
    (10.0, -8.0, 0.0, 34.0, 0.0),
    (0.0, -10.0, 0.0, 27.0, 4.0),
    (35.0, -10.0, 0.0, 27.0, 0.0),
]


@pytest.mark.parametrize(("strike_u", "strike_v", "face", "loft", "lie"), CASES)
def test_the_strike_is_recovered_within_its_stated_sigma(strike_u, strike_v, face, loft, lie):
    frames, ball = render(strike_u=strike_u, strike_v=strike_v, face=face, loft=loft, lie=lie)
    shot = prepare(frames, ball)
    assert shot.contact.status == "ok", shot.contact.reason
    result = place(shot, orientation(face, loft, lie))
    assert result.status == "ok", result.reason
    assert result.height_status == "ok", result.height_reason
    assert result.label == "experimental_unqualified"
    err_u = result.impact_offset_mm - strike_u
    err_v = result.impact_height_mm - strike_v
    assert abs(err_u) <= result.impact_offset_sigma_mm and abs(err_u) <= 1.0, err_u
    assert abs(err_v) <= result.impact_height_sigma_mm and abs(err_v) <= 1.0, err_v
    offset_budget = result.diagnostics["offset_uncertainty_budget_mm"]
    height_budget = result.diagnostics["height_uncertainty_budget_mm"]
    for name in (
        "placement_fit_mm",
        "contact_timing_mm",
        "face_angle_mm",
        "lie_mm",
        "face_centre_mm",
    ):
        assert name in offset_budget
    for name in (
        "placement_fit_mm",
        "dynamic_loft_mm",
        "sole_geometry_mm",
        "face_centre_mm",
        "ball_centre_mm",
    ):
        assert name in height_budget
    assert result.impact_offset_sigma_mm == pytest.approx(
        math.sqrt(sum(v * v for v in offset_budget.values())), abs=0.02
    )
    assert result.impact_height_sigma_mm == pytest.approx(
        math.sqrt(sum(v * v for v in height_budget.values())), abs=0.02
    )


@pytest.mark.parametrize("failed_sides", [("high",), ("high", "low")])
def test_refused_uncertainty_refits_preserve_nominal_without_reporting_a_sigma(
    monkeypatch, failed_sides
):
    frames, ball = render(strike_u=6.0, strike_v=-10.0)
    shot = prepare(frames, ball)
    baseline = place(shot)
    solve = ip._Placer.solve

    def refuse_face_perturbation(self, inputs, starts, bracket, *, coarse):
        side = "high" if inputs.face > 0.0 else "low"
        if not coarse and inputs.face != 0.0 and side in failed_sides:
            raise ip._Refused("synthetic_perturbed_head_outside_image")
        return solve(self, inputs, starts, bracket, coarse=coarse)

    monkeypatch.setattr(ip._Placer, "solve", refuse_face_perturbation)
    result = place(shot)
    assert result.status == "ok", result.reason
    assert result.impact_offset_mm == baseline.impact_offset_mm
    assert result.impact_height_mm == baseline.impact_height_mm
    assert result.frames.keys() == baseline.frames.keys()
    assert result.impact_offset_sigma_mm is None
    assert result.impact_height_sigma_mm is None
    assert result.diagnostics["offset_uncertainty_budget_mm"]["face_angle_mm"] is None
    assert result.diagnostics["height_uncertainty_budget_mm"]["face_angle_mm"] is None
    assert result.diagnostics["uncertainty_budget_status"] == "incomplete"
    refused = result.diagnostics["refused_uncertainty_perturbations"]
    assert len(refused) == len(failed_sides)
    assert {r["inputs"]["face"] for r in refused} == {
        1.0 if side == "high" else -1.0 for side in failed_sides
    }
    assert {r["reason"] for r in refused} == {"synthetic_perturbed_head_outside_image"}
    assert "uncertainty unavailable" in ip.caption(result)

    from types import SimpleNamespace

    from openflight.camera import impact_live

    reading = impact_live._reading(result, SimpleNamespace(face=None))
    assert reading["status"] == "ok"
    assert reading["impact_offset_mm"] == round(baseline.impact_offset_mm, 2)
    assert reading["impact_offset_sigma_mm"] is None
    assert reading["impact_height_sigma_mm"] is None
    assert reading["notes"] == list(result.notes)
    assert "uncertainty budget incomplete" in reading["notes"][0]
    candidate = impact_live._candidate({**reading, "input_label": "estimated"}, "placement")
    assert candidate.value == reading["impact_offset_mm"]
    assert candidate.uncertainty is None


@pytest.mark.parametrize(
    "input_name, budget_term",
    [("fraction", "contact_timing_mm"), ("sole_width", "sole_geometry_mm")],
)
def test_refused_timing_and_combined_geometry_terms_are_unknown(
    monkeypatch, input_name, budget_term
):
    frames, ball = render(strike_u=6.0, strike_v=-10.0)
    shot = prepare(frames, ball)
    solve = ip._Placer.solve
    nominal = {}

    def refuse_perturbation(self, inputs, starts, bracket, *, coarse):
        if coarse:
            nominal[input_name] = getattr(inputs, input_name)
        elif getattr(inputs, input_name) != nominal[input_name]:
            raise ip._Refused("synthetic_perturbation_refused")
        return solve(self, inputs, starts, bracket, coarse=coarse)

    monkeypatch.setattr(ip._Placer, "solve", refuse_perturbation)
    result = place(shot)
    assert result.status == result.height_status == "ok"
    assert result.impact_offset_sigma_mm is result.impact_height_sigma_mm is None
    assert result.diagnostics["offset_uncertainty_budget_mm"][budget_term] is None
    assert result.diagnostics["height_uncertainty_budget_mm"][budget_term] is None
    assert len(result.diagnostics["refused_uncertainty_perturbations"]) == 2


def test_a_measured_contact_instant_is_placed_with_its_own_sigma():
    """C13b: the ball's departure fit gives the instant inside the bracket; its sigma, not
    the uniform midpoint's, enters the contact-timing budget."""
    frames, ball = render(strike_u=8.0, strike_v=-11.0)
    midpoint = prepare(frames, ball)
    rest = midpoint.contact.last_rest_frame
    instant = {
        "last_rest_frame": rest,
        "fraction": 0.5,
        "fraction_sigma": 0.02,
        "source": "ball_departure_extrapolation",
    }
    measured = prepare(frames, ball, contact_instant=instant)

    assert midpoint.contact_fraction_source == "uniform_midpoint"
    assert measured.contact_fraction_source == "ball_departure_extrapolation"
    assert measured.contact_fraction_sigma == 0.02
    tight = place(measured).diagnostics["offset_uncertainty_budget_mm"]["contact_timing_mm"]
    loose = place(midpoint).diagnostics["offset_uncertainty_budget_mm"]["contact_timing_mm"]
    assert tight < loose
    # an instant for another bracket is not used, and says so
    other = prepare(frames, ball, contact_instant={**instant, "last_rest_frame": rest + 2})
    assert other.contact_fraction_source == "uniform_midpoint"
    assert "bracket" in other.contact_fraction_note


def test_measured_contact_centre_fraction_survives_the_producer_adapter():
    frames, ball = render(strike_u=8.0, strike_v=-11.0)
    times = np.arange(len(frames)) / FPS + EXPOSURE_MS / 2000.0
    contact_s = CONTACT_TIME / FPS
    stamps = 1_000_000_000 + np.round(np.arange(len(frames)) * 1e9 / FPS).astype(np.int64)
    record = ball_launch_fallback._contact_record(
        SimpleNamespace(contact_sd_s=0.0001, contact_s=contact_s),
        times,
        stamps,
        EXPOSURE_MS * 1000.0,
    )
    assert record["time_basis"] == "exposure_centres"
    instant = session.shot_contact_instant({"camera_fallback_launch": {"contact": record}}, FPS)
    shot = prepare(frames, ball, contact_instant=instant)
    placer = ip._Placer(shot, ip.ClubModel.for_club(shot.club))
    assert placer.contact_ms(shot.contact_fraction) == pytest.approx(contact_s * 1000.0)
    assert shot.contact_time_basis == "exposure_centres"
    result = place(shot)
    assert result.status == "ok", result.reason
    assert result.impact_offset_mm == pytest.approx(8.0, abs=0.5)
    assert result.impact_height_mm == pytest.approx(-11.0, abs=0.5)
    assert result.diagnostics["contact_time_basis"] == "exposure_centres"


@pytest.mark.parametrize("basis", [None, "unknown", "exposure_centres"])
@pytest.mark.parametrize("accepted", [False, True])
def test_contact_basis_only_changes_explicit_accepted_measured_instants(basis, accepted):
    frames, ball = render(strike_u=8.0, strike_v=-11.0)
    instant = {
        "last_rest_frame": 14 if accepted else 12,
        "fraction": 0.25,
        "source": "custom_source",
        "time_basis": basis,
    }
    shot = prepare(frames, ball, contact_instant=instant)
    placer = ip._Placer(shot, ip.ClubModel.for_club(shot.club))
    is_centre = accepted and basis == "exposure_centres"
    expected_offset = EXPOSURE_MS / 2.0 if is_centre else EXPOSURE_MS
    expected = (14 + shot.contact_fraction) * 1000.0 / FPS + expected_offset
    assert placer.contact_ms(shot.contact_fraction) == pytest.approx(expected)
    assert shot.contact_time_basis == ("exposure_centres" if is_centre else None)
    if accepted and basis == "exposure_centres":
        given = prepare(frames, ball, contact_instant=instant, contact_fraction=0.3)
        assert given.contact_time_basis is None
        assert given.contact_fraction_source == "given"


@pytest.mark.parametrize("basis", [None, "exposure_centres", "exposure_ends"])
def test_known_contact_adapter_normalizes_legacy_centres_and_refuses_conflicts(basis):
    record = {
        "status": "measured",
        "fraction": 0.25,
        "last_rest_frame": 14,
        "source": "custom_source",
    }
    if basis is not None:
        record["time_basis"] = basis
    instant = session.shot_contact_instant({"camera_fallback_launch": {"contact": record}}, FPS)
    if basis == "exposure_ends":
        assert instant is None
    else:
        assert instant["time_basis"] == "exposure_centres"


def test_refused_contact_and_ball_clock_do_not_adopt_a_measured_basis(monkeypatch):
    frames, ball = render(strike_u=8.0, strike_v=-11.0)
    instant = {"last_rest_frame": 14, "fraction": 1.1, "time_basis": "exposure_centres"}
    invalid = prepare(frames, ball, contact_instant=instant)
    assert invalid.contact_time_basis is None
    assert invalid.contact_fraction_source == "uniform_midpoint"
    monkeypatch.setattr(
        il,
        "find_contact",
        lambda *_: il.ContactEstimate("rejected", "synthetic_no_departure", reference_frames=8),
    )
    refused = prepare(frames, ball, contact_instant={**instant, "fraction": 0.25})
    assert refused.contact.status == "rejected"
    assert refused.contact_time_basis is None
    clocked = prepare(frames, ball, ball_clock_frames=14.25)
    assert clocked.contact_fraction_source == "ball_clock"
    assert clocked.contact_time_basis is None
    placer = ip._Placer(clocked, ip.ClubModel.for_club(clocked.club))
    assert placer.contact_ms(clocked.contact_fraction) == pytest.approx(
        14.25 * 1000.0 / FPS + EXPOSURE_MS
    )


def test_the_model_shaft_axis_is_used_when_the_head_corner_is_off_axis():
    """The unchanged rendered axis supplies positive robust rows on both frames."""
    frames, ball = render(strike_u=8.0, strike_v=-11.0, model_shaft=True)
    shot = prepare(frames, ball)
    with_shaft = place(shot)
    without = place(shot, shaft_constraint=False)

    assert with_shaft.status == "ok" and with_shaft.height_status == "ok", with_shaft.reason
    assert with_shaft.diagnostics["shaft_constraint"]["status"] == "fitted"
    assert with_shaft.diagnostics["shaft_constraint"]["detected_frames"] == [14, 15]
    assert with_shaft.diagnostics["shaft_constraint"]["used_frames"] == [14, 15]
    assert without.diagnostics["shaft_constraint"]["status"] == "off"
    for frame in with_shaft.diagnostics["frames"].values():
        assert frame["edges"]["shaft"]["found"] is True and frame["edges"]["shaft"]["rows"] > 0
        assert frame["edges"]["shaft"]["rows_kept"] == frame["edges"]["shaft"]["rows"] == 8
        assert frame["edges"]["shaft"]["weight"] > 0.0
    assert "shaft_line_mm" in with_shaft.diagnostics["height_uncertainty_budget_mm"]
    assert "shaft_line_mm" in with_shaft.diagnostics["offset_uncertainty_budget_mm"]
    assert abs(with_shaft.impact_height_mm + 11.0) <= 1.0
    assert abs(with_shaft.impact_offset_mm - 8.0) <= 1.0


def test_the_shaft_s_foot_is_read_from_the_reference_file_s_hosel_cut():
    """C14: the model shaft's foot is the midpoint of the hosel cut the current outline file
    draws at the heel end (never a hard-coded point): moved with the outline, it moves."""
    foot = ip.hosel_axis_foot(OUTLINE)
    heel = OUTLINE[int(np.argmin(OUTLINE[:, 0]))]
    assert foot is not None and foot[0] > heel[0] and foot[1] > heel[1]
    assert ip.ClubModel.for_club("7-iron").hosel_foot_uv == pytest.approx(foot)
    shifted = ip.hosel_axis_foot(OUTLINE + np.array([3.0, -2.0]))
    assert shifted == pytest.approx((foot[0] + 3.0, foot[1] - 2.0))
    # the cut is straight: every vertex between its ends lies on it
    assert math.hypot(foot[0] - heel[0], foot[1] - heel[1]) > 3.0


def test_a_steep_shaft_barely_moves_a_height_the_sole_edge_misreads():
    """What the shaft can and cannot do (measured, not tuned): the shaft line is steep in
    this view, so a height error moves it mostly along itself. With a sole 70 % narrower than
    the model's the height reads ~1.3 mm low with or without the shaft (within 0.1 mm of
    each other): the brief's 1 mm recovery is not reached by the shaft alone."""
    frames, ball = render(strike_u=8.0, strike_v=-11.0, model_shaft=True, sole_scale=0.3)
    shot = prepare(frames, ball)
    with_shaft, without = place(shot), place(shot, shaft_constraint=False)

    assert with_shaft.diagnostics["shaft_constraint"]["status"] == "fitted"
    assert with_shaft.diagnostics["shaft_constraint"]["used_frames"] == [14, 15]
    assert all(
        frame["edges"]["shaft"]["rows_kept"] == frame["edges"]["shaft"]["rows"] == 8
        for frame in with_shaft.diagnostics["frames"].values()
    )
    assert abs(with_shaft.impact_height_mm - without.impact_height_mm) < 0.1
    assert 1.0 < abs(without.impact_height_mm + 11.0) < 2.0


def test_a_head_without_model_shaft_reports_the_detected_line_as_unused():
    frames, ball = render(strike_u=8.0, strike_v=-11.0)
    shot = prepare(frames, ball)
    result = place(shot)
    assert result.status == "ok"
    diagnostic = result.diagnostics["shaft_constraint"]
    assert diagnostic["status"] == "detected_not_used"
    assert diagnostic["detected_frames"] == [14, 15]
    assert diagnostic["used_frames"] == []
    assert all(
        frame["edges"]["shaft"]["rows_kept"] == 0 for frame in result.diagnostics["frames"].values()
    )


def test_a_hollow_head_is_placed_from_its_rim():
    frames, ball = render(strike_u=8.0, strike_v=-11.0, hollow=True)
    result = place(prepare(frames, ball))
    assert result.status == "ok", result.reason
    assert result.impact_offset_mm == pytest.approx(8.0, abs=1.0)
    assert result.impact_height_mm == pytest.approx(-11.0, abs=1.0)


def test_the_diagnostics_name_the_model_inputs_edges_and_blur():
    frames, ball = render(strike_u=4.0, strike_v=-10.0)
    result = place(prepare(frames, ball))
    assert result.status == "ok", result.reason
    diagnostics = result.diagnostics
    assert diagnostics["bracket_frames"] == [14, 15]
    assert diagnostics["orientation"]["face_angle"]["source"] == "given"
    assert diagnostics["club_model"]["category"] == "iron"
    frames_fit = diagnostics["frames"]
    for frame in ("14", "15"):
        entry = frames_fit[frame]
        assert entry["edges"]["toe"]["accepted"] >= ip.MIN_EDGE_SAMPLES["toe"]
        assert entry["edges"]["sole"]["accepted"] >= ip.MIN_EDGE_SAMPLES["sole"]
        assert entry["edges"]["toe"]["predicted_blur_px"] >= 0.0
    assert diagnostics["normal_speed_mm_per_ms"] > 0.0
    assert diagnostics["ball_centre_above_surface_mm"] == pytest.approx(il.BALL_RADIUS_MM, abs=1.0)
    assert diagnostics["gear_effect"]["status"] == "not_applied"


def test_a_face_centre_anchor_moves_only_the_point_the_strike_is_read_from():
    frames, ball = render(strike_u=6.0, strike_v=-10.0)
    shot = prepare(frames, ball)
    base = place(shot)
    moved = place(
        shot,
        centre_from_toe=il.Labelled(IRON["centre_from_toe_mm"] - 5.0, 0.0, il.RESEARCH_OVERRIDE),
        centre_height=il.Labelled(
            IRON["centre_above_leading_edge_mm"] + 3.0, 1.0, "face_photo_marks_n3"
        ),
    )
    assert moved.impact_offset_mm == pytest.approx(base.impact_offset_mm - 5.0, abs=1e-6)
    assert moved.impact_height_mm == pytest.approx(base.impact_height_mm - 3.0, abs=1e-6)
    model = moved.diagnostics["club_model"]
    assert model["centre_from_toe"]["source"] == il.RESEARCH_OVERRIDE
    assert model["centre_height"]["source"] == "face_photo_marks_n3"
    assert moved.diagnostics["offset_uncertainty_budget_mm"]["face_centre_mm"] == 0.0
    assert moved.diagnostics["contact_from_toe_mm"] == base.diagnostics["contact_from_toe_mm"]


# --- orientation inputs --------------------------------------------------------------


def test_a_wrong_face_angle_shifts_the_reading_as_its_budget_term_says():
    frames, ball = render(strike_u=6.0, strike_v=-10.0, face=5.0)
    shot = prepare(frames, ball)
    right = place(shot, orientation(5.0))
    wrong = place(shot, orientation(0.0, sigma=1.0))
    wide = place(shot, orientation(0.0, sigma=5.0))
    assert right.status == wrong.status == wide.status == "ok"
    per_degree = wrong.diagnostics["offset_uncertainty_budget_mm"]["face_angle_mm"] / 1.0
    shift = abs(wrong.impact_offset_mm - right.impact_offset_mm)
    assert shift == pytest.approx(5.0 * per_degree, rel=0.4, abs=0.4)
    assert wide.diagnostics["offset_uncertainty_budget_mm"]["face_angle_mm"] == pytest.approx(
        5.0 * per_degree, rel=0.25, abs=0.2
    )
    assert wide.impact_offset_sigma_mm > wrong.impact_offset_sigma_mm
    assert abs(wide.impact_offset_mm - 6.0) <= 1.5 * wide.impact_offset_sigma_mm


def test_a_wrong_loft_shifts_the_height_as_its_budget_term_says():
    frames, ball = render(strike_u=0.0, strike_v=-10.0, loft=27.0)
    shot = prepare(frames, ball)
    right = place(shot, orientation(loft=27.0))
    wrong = place(shot, orientation(loft=21.0, sigma=1.0))
    wide = place(shot, orientation(loft=21.0, sigma=6.0))
    per_degree = wrong.diagnostics["height_uncertainty_budget_mm"]["dynamic_loft_mm"] / 1.0
    shift = abs(wrong.impact_height_mm - right.impact_height_mm)
    assert shift > 0.5
    assert shift == pytest.approx(6.0 * per_degree, rel=0.4, abs=0.5)
    assert wide.impact_height_sigma_mm > wrong.impact_height_sigma_mm
    assert abs(wide.impact_height_mm + 10.0) <= 1.5 * wide.impact_height_sigma_mm


def test_priors_are_labelled_and_never_measured():
    prior = ip.orientation_priors("7-iron")
    face = il.FaceInputs.priors("7-iron")
    assert prior.face_angle == face.face_angle
    assert prior.dynamic_loft == face.dynamic_loft
    assert prior.lie.value == 0.0 and prior.lie.source == ip.PRIOR_LIE
    assert prior.lie.sigma == ip.LIE_PRIOR_SIGMA_DEG
    for entry in prior.as_dict().values():
        assert "measured" not in entry["source"]


def test_the_d_plane_metrics_enter_with_their_status_sigma_and_label():
    from openflight.camera.impact_angle_evidence import ANGLE_SIGMA_BY_STATUS

    face = Metric(
        2.0, "calculated", "D-plane inversion of the fitted launch model", "deg", "target_line"
    )
    loft = Metric(24.0, "estimated", "D-plane inversion of the fitted launch model", "deg")
    got = ip.orientation_from_collision(
        face, loft, club="7-iron", handedness="right", target_line_offset_deg=0.5
    )
    assert got.face_angle.value == pytest.approx(1.5)
    assert got.face_angle.sigma == ANGLE_SIGMA_BY_STATUS["calculated"]
    assert got.face_angle.source.startswith("calculated")
    assert got.dynamic_loft.value == 24.0
    assert got.dynamic_loft.sigma == ANGLE_SIGMA_BY_STATUS["estimated"]
    assert got.lie.source == ip.PRIOR_LIE
    left = ip.orientation_from_collision(
        face, loft, club="7-iron", handedness="left", target_line_offset_deg=0.5
    )
    assert left.face_angle.value == pytest.approx(-1.5)
    missing = Metric(None, "not_measured", None, "deg", reason="no accepted club path")
    fallback = ip.orientation_from_collision(missing, loft, club="7-iron")
    assert fallback.face_angle.source == il.PRIOR_SQUARE
    assert "no accepted club path" in fallback.notes[0]
    unknown_frame = ip.orientation_from_collision(face, loft, club="7-iron")
    assert unknown_frame.face_angle.source == il.PRIOR_SQUARE


D_PLANE_SOURCE = "D-plane inversion of the fitted launch model"


def collision_record(
    face=2.0, face_status="calculated", frame="unit_boresight", loft=24.0, loft_status="estimated"
):
    """A shot's recorded collision-model block, as ``CollisionResult.to_dict`` writes it."""
    return {
        "model_version": "test",
        "metrics": {
            "face_angle": Metric(face, face_status, D_PLANE_SOURCE, "deg", frame).to_dict(),
            "dynamic_loft": Metric(loft, loft_status, D_PLANE_SOURCE, "deg").to_dict(),
            "spin_rate": Metric(5000.0, "calculated", D_PLANE_SOURCE, "rpm").to_dict(),
        },
    }


def capture_angle(value: float) -> il.Labelled:
    """A face angle bound to the shot's own capture (the 2D route's independent angle)."""
    from openflight.camera.impact_angle_evidence import AngleEvidence

    evidence = AngleEvidence(
        metric="face_angle",
        value_deg=value,
        source="camera_face",
        status="measured",
        frame="unit_boresight",
        note=None,
        shot_number=1,
        capture_npz_sha256="0" * 64,
        observation_ids=("camera-face-1",),
        sensor_interval_ns=(1, 2),
        reference_point="face_normal",
        sigma_deg=2.0,
    )
    return il.Labelled(value, 2.0, "camera_face", evidence)


def test_a_shots_orientation_is_its_capture_angle_then_its_d_plane_then_the_prior():
    from openflight.camera.impact_angle_evidence import ANGLE_SIGMA_BY_STATUS

    priors = il.FaceInputs.priors("7-iron")
    own = priors.with_changes(face_angle=capture_angle(1.0))
    got = ip.orientation_for_shot(own, collision_record(), club="7-iron", handedness="right")
    assert got.face_angle == own.face_angle
    assert got.dynamic_loft.value == 24.0
    assert got.dynamic_loft.sigma == ANGLE_SIGMA_BY_STATUS["estimated"]
    assert got.dynamic_loft.source.startswith("estimated")
    assert got.lie.source == ip.PRIOR_LIE
    assert got.provenance() == {
        "face_angle": {"origin": ip.ORIGIN_CAPTURE, "label": "measured"},
        "dynamic_loft": {"origin": ip.ORIGIN_D_PLANE, "label": "estimated"},
        "lie": {"origin": ip.ORIGIN_PRIOR, "label": "estimated"},
    }
    d_plane = ip.orientation_for_shot(priors, collision_record(), club="7-iron")
    assert d_plane.face_angle.value == 2.0
    assert d_plane.face_angle.source.startswith("calculated")
    assert d_plane.provenance()["face_angle"] == {
        "origin": ip.ORIGIN_D_PLANE,
        "label": "calculated",
    }
    none = ip.orientation_for_shot(priors, None, club="7-iron")
    assert none.values() == ip.orientation_priors("7-iron").values()
    assert {p["origin"] for p in none.provenance().values()} == {ip.ORIGIN_PRIOR}
    assert {p["label"] for p in none.provenance().values()} == {"estimated"}


def test_a_d_plane_angle_the_shot_could_not_give_falls_to_its_prior_and_says_why():
    priors = il.FaceInputs.priors("7-iron")
    record = collision_record()
    record["metrics"]["face_angle"] = Metric(
        None, "not_measured", D_PLANE_SOURCE, "deg", reason="missing accepted club path"
    ).to_dict()
    got = ip.orientation_for_shot(priors, record, club="7-iron")
    assert got.face_angle.source == il.PRIOR_SQUARE
    assert got.provenance()["face_angle"]["origin"] == ip.ORIGIN_PRIOR
    assert "missing accepted club path" in got.notes[0]
    assert got.provenance()["dynamic_loft"]["origin"] == ip.ORIGIN_D_PLANE


def test_a_target_line_d_plane_face_comes_into_the_analysis_orientation():
    priors = il.FaceInputs.priors("7-iron")
    record = collision_record(frame="target_line")
    right = ip.orientation_for_shot(priors, record, club="7-iron", target_line_offset_deg=0.5)
    left = ip.orientation_for_shot(
        priors, record, club="7-iron", handedness="left", target_line_offset_deg=0.5
    )
    assert right.face_angle.value == pytest.approx(1.5)
    assert left.face_angle.value == pytest.approx(-1.5)
    unknown = ip.orientation_for_shot(priors, record, club="7-iron")
    assert unknown.provenance()["face_angle"]["origin"] == ip.ORIGIN_PRIOR
    start = {"config": {"target_line": {"horizontal_offset_deg": 0.5}}}
    assert session.target_line_offset_deg(start) == 0.5
    assert session.target_line_offset_deg({}) is None


def test_a_shaft_lie_becomes_the_faces_roll_against_the_static_lie():
    lie = ip.lie_from_shaft(65.3, 3.0, "7-iron", "camera_lower_shaft")
    assert lie.value == pytest.approx(-3.0)  # more upright than built: toe down (C17)
    assert lie.sigma == 3.0 and lie.source == "camera_lower_shaft"


def test_the_shots_own_shaft_lie_replaces_the_static_lie_prior():
    """C11d: a dynamic-lie record the camera measured becomes the placement's lie; its sigma is
    never under the prior's (the estimate is unvalidated), its frame-to-frame change if larger."""
    record = {
        "value": 65.3,
        "status": "model_geometry",
        "source": "camera lower shaft",
        "diagnostics": {"fits": [{"angle_deg": 64.1}, {"angle_deg": 64.9}]},
    }
    lie = ip.shaft_lie_input(record, "7-iron")
    assert lie.value == pytest.approx(62.3 - 65.3)
    assert lie.sigma == pytest.approx(ip.LIE_PRIOR_SIGMA_DEG)
    assert lie.source.startswith("camera lower shaft")
    record["diagnostics"]["fits"][1]["angle_deg"] = 70.0
    assert ip.shaft_lie_input(record, "7-iron").sigma == pytest.approx(5.9)
    for refused in ({"status": "not_measured", "value": None}, None, {"status": "model_geometry"}):
        assert ip.shaft_lie_input(refused, "7-iron") is None


def test_the_club_stage_s_shaft_at_contact_is_the_lie_when_the_post_shot_reader_has_none():
    """C14: the shot record's club-stage shaft inclination (absolute, at contact) becomes the
    face's roll against the static lie when the post-shot shaft reader refused."""
    shot = {
        "camera_fusion_processing": {
            "club_delivery": {
                "shaft": {
                    "status": "measured",
                    "inclination_deg": 66.2,
                    "per_frame_deg": {"43": 67.7, "44": 65.6},
                }
            }
        }
    }
    refused = {"status": "not_measured", "value": None, "reason": "no masks"}
    lie = ip.shot_lie_input(refused, shot, "7-iron")
    assert lie.value == pytest.approx(62.3 - 66.2)
    assert lie.sigma == pytest.approx(ip.LIE_PRIOR_SIGMA_DEG)
    assert lie.source.startswith("camera club stage")
    # the post-shot reader's own reading stands first
    own = {"value": 60.0, "status": "model_geometry", "source": "camera lower shaft"}
    assert ip.shot_lie_input(own, shot, "7-iron").value == pytest.approx(62.3 - 60.0)
    assert ip.shot_lie_input(refused, {}, "7-iron") is None


def _shaft_elevation_deg(face, loft, lie, static=62.3):
    """The world elevation of the category shaft the placement draws from the head axes."""
    toe, up, normal = ip.head_axes(face, loft, lie)
    lo, static = math.radians(loft), math.radians(static)
    vertical = math.cos(lo) * up + math.sin(lo) * normal
    direction = -math.cos(static) * toe + math.sin(static) * vertical
    return math.degrees(math.asin(-direction[1] / np.linalg.norm(direction)))


def test_a_shaft_more_upright_than_the_static_lie_is_a_toe_down_roll():
    """C17: Oct 27 shot 1's shaft stood at 66.2 deg against the 7-iron's 62.3 static lie. A
    shaft more upright than the club was built for is toe DOWN; the roll that turns the head
    so its own shaft stands at the measured inclination is static - shaft."""
    lie = ip.lie_from_shaft(66.2, 4.0, "7-iron", "camera")
    assert lie.value == pytest.approx(-3.9)
    assert _shaft_elevation_deg(5.2, 23.4, lie.value) == pytest.approx(66.2, abs=0.5)


def test_head_axes_toe_up_roll_raises_the_toe_and_flattens_the_shaft():
    """The roll convention, pinned against a drawn case: a toe-up roll (+) lifts the toe end
    of the score lines (level frame: y down) and lays the shaft at the heel flatter."""
    toe, _up, _normal = ip.head_axes(0.0, 0.0, 5.0)
    assert toe[1] == pytest.approx(-math.sin(math.radians(5.0)))
    assert _shaft_elevation_deg(0.0, 0.0, 5.0) == pytest.approx(62.3 - 5.0, abs=1e-6)
    assert _shaft_elevation_deg(0.0, 0.0, -5.0) == pytest.approx(62.3 + 5.0, abs=1e-6)


def test_the_lens_height_is_the_one_the_face_inputs_carry():
    from openflight.rig_geometry import RigGeometry

    rig_file = json.loads(
        (
            Path(__file__).resolve().parents[1] / "config" / "enclosure_v3_rig_geometry.json"
        ).read_text(encoding="utf-8")
    )
    rig = RigGeometry(**{**rig_file, "lens_height_above_floor_mm": LENS_HEIGHT_MM})
    shot = {
        "scene_heights": {
            "in_force": {
                "source": "solved_session",
                "lens_height_m": 0.07,
                "surface_height_sigma_m": 0.004,
            }
        }
    }
    value, sigma, source = session.shot_lens_height_mm(shot, {}, rig)
    face = session.shot_face_inputs(
        shot,
        "7-iron",
        "right",
        {},
        lens_height_mm=value,
        lens_height_sigma_mm=sigma,
        lens_height_source=source,
    )
    scene = ip.SceneHeights.from_face_inputs(face)
    assert scene.lens_height == face.lens_height
    assert (scene.lens_height.value, scene.lens_height.sigma, scene.lens_height.source) == (
        pytest.approx(70.0),
        pytest.approx(4.0),
        "solved_session",
    )
    assert scene.ball_height.value == il.BALL_RADIUS_MM
    assert scene.ball_height.source == ip.BALL_ON_SURFACE


# --- hand ------------------------------------------------------------------------------


def test_a_left_handed_swing_is_read_through_the_mirror():
    frames, ball = render(strike_u=9.0, strike_v=-12.0, face=3.0)
    right = place(prepare(frames, ball), orientation(3.0))
    mirrored = np.ascontiguousarray(frames[:, :, ::-1])
    left_ball = il.RestingBall(WIDTH - 1 - ball.x, ball.y, ball.diameter_px)
    left = place(prepare(mirrored, left_ball, handedness="left"), orientation(3.0))
    assert left.status == "ok" and left.handedness == "left"
    assert left.impact_offset_mm == pytest.approx(right.impact_offset_mm, abs=0.2)
    assert left.impact_height_mm == pytest.approx(right.impact_height_mm, abs=0.2)


# --- refusals --------------------------------------------------------------------------


def test_a_shot_without_a_ball_range_is_refused_with_the_contact_reason():
    frames, ball = render(strike_u=0.0, strike_v=-10.0)
    result = place(prepare(frames, ball, ball_range_mm=None))
    assert result.status == "rejected"
    assert result.reason == "no_ball_range_for_this_shot"
    assert result.impact_offset_mm is None and result.impact_height_mm is None


def test_a_club_with_no_outline_model_is_refused():
    frames, ball = render(strike_u=0.0, strike_v=-10.0)
    result = place(prepare(frames, ball, club="driver"))
    assert result.status == "rejected"
    assert result.reason == "no_outline_model_for_category_driver"


def test_a_non_finite_orientation_is_refused():
    frames, ball = render(strike_u=0.0, strike_v=-10.0)
    result = place(prepare(frames, ball), orientation(face=math.nan))
    assert result.status == "rejected"
    assert result.reason == "orientation_face_angle_not_finite"


def test_a_head_the_camera_never_sees_is_refused_by_name():
    frames, ball = render(strike_u=0.0, strike_v=-10.0, show_head=False)
    shot = prepare(frames, ball)
    assert shot.contact.status == "ok", shot.contact.reason
    result = place(shot)
    assert result.status == "rejected"
    assert result.reason.startswith("head_not_found_on_frame_14")


def test_a_strike_beyond_the_toe_is_refused():
    frames, ball = render(strike_u=58.0, strike_v=-10.0)
    result = place(prepare(frames, ball))
    assert result.status == "rejected"
    assert result.reason.endswith("_mm_beyond_the_toe")


# --- the S4 hook -----------------------------------------------------------------------


def test_the_gear_effect_hook_iterates_until_the_strike_settles():
    frames, ball = render(strike_u=10.0, strike_v=-10.0)
    shot = prepare(frames, ball)
    calls = []

    def update(placement, current):
        calls.append(placement.impact_offset_mm)
        shift = 0.02 * placement.impact_offset_mm
        return ip.Orientation(
            face_angle=il.Labelled(shift, current.face_angle.sigma, "gear_corrected"),
            dynamic_loft=current.dynamic_loft,
            lie=current.lie,
        )

    result = ip.refine_with_orientation_update(shot, orientation(), update, scene=SCENE)
    assert result.status == "ok", result.reason
    loop = result.diagnostics["gear_effect"]
    assert loop["status"] == "converged"
    assert 1 <= loop["iterations"] <= ip.GEAR_LOOP_MAX_ITERATIONS
    assert loop["moved_mm"][-1] < ip.GEAR_LOOP_TOLERANCE_MM
    assert len(calls) == loop["iterations"]
    assert result.diagnostics["orientation"]["face_angle"]["source"] == "gear_corrected"


# --- the session route and the CLI -------------------------------------------------------


CLIP = "camera_20261031_100001_000_001"


def write_session(
    tmp_path: Path, *, strike_u=7.0, strike_v=-11.0, loft=27.0, angles: str = "capture"
) -> Path:
    """A recorded session of one rendered shot; ``angles``: capture-bound or D-plane."""
    frames, ball = render(strike_u=strike_u, strike_v=strike_v, loft=loft)
    run = tmp_path / "tester" / "arm6" / "paired" / "run-01"
    clip = run / "arm6" / "camera" / CLIP
    clip.mkdir(parents=True)
    np.savez(
        clip / "frames.npz",
        frames=frames,
        pre_trigger_count=np.int32(15),
        exposure_us=np.full(len(frames), EXPOSURE_MS * 1000.0),
        sensor_timestamp_ns=1_000_000_000
        + np.arange(len(frames), dtype=np.int64) * round(1e9 / FPS),
    )
    (clip / "metadata.json").write_text(
        json.dumps({"delivered_fps": FPS, "settings": {"mirror_horizontal": False}}),
        encoding="utf-8",
    )
    rig = json.loads(
        (
            Path(__file__).resolve().parents[1] / "config" / "enclosure_v3_rig_geometry.json"
        ).read_text(encoding="utf-8")
    )
    rig.update(iwr_offset_mm=[0.0, 0.0, 0.0], lens_height_above_floor_mm=LENS_HEIGHT_MM)
    ball_point = ball_centre()
    start = {
        "type": "session_start",
        "session_uuid": "synthetic-session",
        "config": {
            "golfer": {"handed": "RH", "source": "setup"},
            "rig_geometry": {
                "snapshot": {"parameters": rig},
                "lens": {"focal_px_by_arm": {"arm6": FOCAL}},
            },
            "scene": {
                "reference": "hitting_surface",
                "lens_height_used_m": LENS_HEIGHT_MM / 1000.0,
                "lens_height_used_source": "rig_nominal",
                "ball_height_m": il.BALL_RADIUS_MM / 1000.0,
                "ball_height_basis": "one_radius_above_the_hitting_surface",
            },
        },
    }
    shot = {
        "type": "shot_detected",
        "shot_number": 1,
        "club": "7-iron",
        "club_speed_mph": CLUB_SPEED / session.MPH_TO_MPS,
        "ball_range_m": float(np.linalg.norm(ball_point)) / 1000.0,
        "ball_range_source": "iwr_post_impact",
        "ball_range_uncertainty_m": 0.03,
        "metrics": {
            "dynamic_loft": {"value": loft, "status": "calculated"},
            "face_angle": {"value": 0.0, "status": "calculated", "frame": "unit_boresight"},
            "attack_angle": {"value": ATTACK_DEG, "status": "measured"},
        },
    }
    if angles == "d_plane":
        del shot["metrics"]["face_angle"], shot["metrics"]["dynamic_loft"]
        shot["collision_model"] = collision_record(
            face=0.0, face_status="calculated", loft=loft, loft_status="calculated"
        )
    bind_test_angles(shot, clip / "frames.npz")
    bind_test_range(shot, clip / "frames.npz", "synthetic-session")
    events = [
        start,
        {"type": "camera_capture", "shot_number": 1, "capture_path": f"/srv/sessions/{CLIP}"},
        shot,
    ]
    (run / "session_20261031_100000_arm6.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8"
    )
    return tmp_path / "tester"


def test_the_session_route_reads_the_shots_own_d_plane_and_scene(tmp_path):
    root = write_session(tmp_path)
    report = ip.analyse_session(root)
    row = report["rows"][0]
    assert row["label"] == "experimental_unqualified"
    assert row["status"] == "ok", row["reason"]
    assert row["height_status"] == "ok", row["height_reason"]
    # The session's resting-ball detector puts the ball 1 px (1.7 mm) off the rendered centre.
    assert row["impact_offset_mm"] == pytest.approx(7.0, abs=3.0)
    assert row["impact_height_mm"] == pytest.approx(-11.0, abs=3.0)
    assert abs(row["impact_offset_mm"] - 7.0) <= row["impact_offset_sigma_mm"]
    assert abs(row["impact_height_mm"] + 11.0) <= row["impact_height_sigma_mm"]
    assert row["dynamic_loft_source"] == "synthetic_independent_angle"
    # the rendered lower shaft is read (C11d): the lie is the shot's own, not the prior
    assert row["lie_source"].startswith("camera lower shaft")
    assert row["lens_height_source"] == il.RIG_LENS_HEIGHT


@pytest.mark.parametrize(
    "entry,handedness,aim,expected,reason",
    [
        ({"value": 7.0, "label": "measured", "frame": "unit_boresight"}, "right", None, 7.0, None),
        ({"value": 7.0, "label": "calculated", "frame": "target_line"}, "right", 3.0, 4.0, None),
        (
            {"value": 7.0, "label": "model_geometry", "frame": "target_line"},
            "left",
            3.0,
            -4.0,
            None,
        ),
        (
            {
                "value": 7.0,
                "label": "estimated",
                "frame": "unit_boresight",
                "experimental": True,
                "reason": "weak track",
            },
            "left",
            None,
            -7.0,
            None,
        ),
        ({}, "right", None, 0.0, "not_recorded_on_this_shot"),
        (
            {"value": float("inf"), "label": "measured", "frame": "unit_boresight"},
            "right",
            None,
            0.0,
            "invalid_value",
        ),
        (
            {"value": True, "label": "measured", "frame": "unit_boresight"},
            "right",
            None,
            0.0,
            "invalid_value",
        ),
        (
            {"value": 7.0, "label": "measured", "frame": "target_line"},
            "right",
            float("nan"),
            0.0,
            "target_line_transform_unknown",
        ),
        (
            {"value": 7.0, "label": "measured", "frame": "target_line"},
            "right",
            True,
            0.0,
            "target_line_transform_unknown",
        ),
        (
            {"value": "bad", "label": "measured", "frame": "unit_boresight"},
            "right",
            None,
            0.0,
            "invalid_value",
        ),
        (
            {"value": float("nan"), "label": "measured", "frame": "unit_boresight"},
            "right",
            None,
            0.0,
            "invalid_value",
        ),
        (
            {"value": 7.0, "label": "unavailable", "frame": "unit_boresight", "reason": "withheld"},
            "right",
            None,
            0.0,
            "withheld",
        ),
        ({"value": 7.0, "label": "measured"}, "right", None, 0.0, "horizontal_frame_unknown"),
        (
            {"value": 7.0, "label": "measured", "frame": "mixed"},
            "right",
            3.0,
            0.0,
            "horizontal_frame_unknown",
        ),
        (
            {"value": 7.0, "label": "measured", "frame": "target_line"},
            "right",
            None,
            0.0,
            "target_line_transform_unknown",
        ),
    ],
)
def test_place_clip_forwards_labelled_path(monkeypatch, entry, handedness, aim, expected, reason):
    captured = {}

    def capture(_shot, _orientation, **kwargs):
        captured.update(kwargs)
        return ip.ImpactPlacement("rejected", "boundary_only")

    monkeypatch.setattr(ip, "place_impact", capture)
    monkeypatch.setattr(ip, "_clip_camera_tilt", lambda *_: None)
    clip = SimpleNamespace(
        face=il.FaceInputs.priors("7-iron"),
        club="7-iron",
        handedness=handedness,
        extra={},
        prepared=object(),
    )
    start = {"config": {"target_line": {"horizontal_offset_deg": aim}}}
    placement, _, _ = ip.place_clip(
        clip,
        {"collision_model": {"inputs": {"club_path": {"source": "shot path", **entry}}}},
        start,
    )
    path = captured["club_path"]
    assert path.value == expected
    provenance = placement.diagnostics["club_path_provenance"]
    assert provenance["reason"] == reason
    if reason:
        assert path.sigma == ip.PATH_PRIOR_SIGMA_DEG
        assert path.source == ip.PRIOR_PATH
        assert provenance["origin"] == ip.ORIGIN_PRIOR
    else:
        assert path.sigma == ip.ANGLE_SIGMA_BY_STATUS[entry["label"]]
        assert path.source.startswith(entry["label"])
        assert provenance["input"] == {"source": "shot path", **entry}
    assert captured["attack_angle"] is clip.face.attack_angle
    json.dumps(placement.as_dict(), allow_nan=False)
    if reason == "invalid_value":
        assert provenance["input"]["value"] is None


def test_session_route_forwards_collision_path(tmp_path, monkeypatch):
    root = write_session(tmp_path)
    events_path = next(root.rglob("*.jsonl"))
    events = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    events[-1]["collision_model"] = {
        "inputs": {
            "club_path": {
                "value": 8.0,
                "label": "calculated",
                "source": "arc",
                "frame": "unit_boresight",
            }
        }
    }
    events_path.write_text(
        "\n".join(json.dumps(event) for event in events) + "\n", encoding="utf-8"
    )
    captured = []

    def capture(_shot, _orientation, **kwargs):
        captured.append(kwargs["club_path"])
        return ip.ImpactPlacement("rejected", "boundary_only")

    monkeypatch.setattr(ip, "place_impact", capture)
    ip.analyse_session(root)
    assert len(captured) == 1
    assert captured[0].value == 8.0
    assert captured[0].source == "calculated (arc)"


def test_the_session_route_takes_the_shots_d_plane_when_it_has_no_capture_angles(tmp_path):
    report = ip.analyse_session(write_session(tmp_path, angles="d_plane"))
    row = report["rows"][0]
    assert row["status"] == "ok", row["reason"]
    assert row["face_angle_source"].startswith("calculated")
    assert row["dynamic_loft_source"].startswith("calculated")
    assert row["dynamic_loft_deg"] == 27.0
    assert row["orientation_origin"] == "face_angle=d_plane dynamic_loft=d_plane lie=given"
    assert row["impact_offset_mm"] == pytest.approx(7.0, abs=3.0)


def test_the_cli_flag_writes_the_placement_report_and_overlays(tmp_path):
    import importlib.util

    script = Path(__file__).resolve().parents[1] / "scripts" / "analysis" / "impact_location.py"
    spec = importlib.util.spec_from_file_location("impact_location_cli_placement", script)
    cli = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = cli
    spec.loader.exec_module(cli)
    root = write_session(tmp_path)
    out = tmp_path / "out"
    assert cli.main([str(root), "--out", str(out), "--placement"]) == 0
    report = json.loads((out / "impact_placement.json").read_text(encoding="utf-8"))
    assert report["schema"] == ip.SCHEMA
    assert report["rows"][0]["status"] == "ok"
    header = (out / "impact_placement.csv").read_text(encoding="utf-8").splitlines()[0]
    assert "impact_offset_sigma_mm" in header and "face_angle_source" in header
    overlay = out / "overlays" / f"placement_{CLIP}.png"
    assert overlay.is_file()
    assert not (out / "impact_location.json").exists()


# --- C22b: the placement degrades within itself; no hand-off to another route --------------


def _hide_toe_on(monkeypatch, hidden_frames):
    """The toe edge is not found on ``hidden_frames`` (glare, blur, a dark toe)."""
    fit_frame, silhouette = ip._Placer.fit_frame, ip._Placer.silhouette  # pylint: disable=protected-access

    def fit(self, inputs, record, *args, **kwargs):
        self._hiding = record.index in hidden_frames  # pylint: disable=protected-access
        try:
            return fit_frame(self, inputs, record, *args, **kwargs)
        finally:
            self._hiding = False  # pylint: disable=protected-access

    def edge(self, inputs, axes, origin, rotation, part):
        if part == "toe" and getattr(self, "_hiding", False):
            return np.zeros((0, 2)), np.zeros((0, 2)), np.zeros((0, 3))
        return silhouette(self, inputs, axes, origin, rotation, part)

    monkeypatch.setattr(ip._Placer, "fit_frame", fit)  # pylint: disable=protected-access
    monkeypatch.setattr(ip._Placer, "silhouette", edge)  # pylint: disable=protected-access


def test_a_frame_without_its_toe_edge_takes_its_heel_toe_from_the_other_frame(monkeypatch):
    # Oct 27 shot 4: f45's toe edge had 2 samples (needs 4), its shaft rows all refused. The
    # carry rides the club's direction, so the swing's own path and attack go in, as the
    # live chain hands the placement the shot's club delivery
    frames, ball = render(strike_u=8.0, strike_v=-11.0)
    shot = prepare(frames, ball)
    swing = {
        "club_path": il.Labelled(PATH_DEG, 2.0, "test: the rendered path"),
        "attack_angle": il.Labelled(ATTACK_DEG, 2.0, "test: the rendered attack"),
    }
    clean = place(shot, **swing)
    after = shot.contact.last_rest_frame + 1
    _hide_toe_on(monkeypatch, {after})
    result = place(shot, **swing)

    assert result.status == "ok", result.reason
    assert result.height_status == "ok", result.height_reason
    assert abs(result.impact_offset_mm - 8.0) <= result.impact_offset_sigma_mm
    assert result.impact_offset_sigma_mm > clean.impact_offset_sigma_mm
    edges = result.diagnostics["frames"][str(after)]["edges"]["toe"]
    assert edges["accepted"] == 0 and edges["carried_from_frame"] == after - 1
    assert edges["carried_sigma_mm"] > 0
    assert any(
        note.startswith(f"toe edge not found on frame {after}: its heel-toe carried from frame")
        for note in result.notes
    )
    assert "toe_carried_mm" in result.diagnostics["offset_uncertainty_budget_mm"]


def test_with_no_toe_edge_on_either_frame_the_placement_refuses_by_name(monkeypatch):
    frames, ball = render(strike_u=8.0, strike_v=-11.0)
    shot = prepare(frames, ball)
    rest = shot.contact.last_rest_frame
    _hide_toe_on(monkeypatch, {rest, rest + 1})
    result = place(shot)

    assert result.status == "rejected"
    assert result.reason.startswith(f"toe_edge_not_found_on_frame_{rest}_0_samples")
