"""Six declared pose-only placement controls through capture-bound preparation."""

import hashlib
import json
import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from openflight.camera import (
    dynamic_lie,
    impact_location as il,
    impact_placement as ip,
    impact_session as session,
)
from openflight.camera.calibrated_projection import build_calibrated_camera_model
from openflight.rig_geometry import geometry_fingerprint
from tests import test_camera_impact_placement as renderer
from tests.camera_helpers import calibration_artifact, camera_placement, mode_profile
from tests.impact_angle_fixtures import bind_test_angles
from tests.impact_range_fixtures import bind_test_range
from tests.test_camera_fusion_processing import _context_kwargs
from tests.test_impact_optics import _unproven_capture_mode

TRUTH = {
    "offset_mm": 7.0,
    "height_mm": -11.0,
    "face_deg": 0.0,
    "loft_deg": 27.0,
    "lie_deg": 0.0,
    "path_deg": 0.0,
    "attack_deg": -8.0,
}


def _camera_rotation():
    yaw, pitch, roll = np.deg2rad([4.0, -3.0, 2.0])
    cy, sy, cp, sp, cr, sr = (
        np.cos(yaw),
        np.sin(yaw),
        np.cos(pitch),
        np.sin(pitch),
        np.cos(roll),
        np.sin(roll),
    )
    return (
        np.array([[cr, sr, 0], [-sr, cr, 0], [0, 0, 1]])
        @ np.array([[1, 0, 0], [0, cp, sp], [0, -sp, cp]])
        @ np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    )


def _render_clip(
    tmp_path,
    monkeypatch,
    *,
    rotation,
    hand="right",
    mirror=False,
    rotate=False,
    bound=True,
    aim_deg=11.0,
):
    step_ns = round(1e9 / renderer.FPS)
    starts_ms = np.arange(22, dtype=float) * step_ns / 1e6
    frames, ball = renderer.render(
        strike_u=TRUTH["offset_mm"],
        strike_v=TRUTH["height_mm"],
        face=TRUTH["face_deg"],
        loft=TRUTH["loft_deg"],
        lie=TRUTH["lie_deg"],
        path_deg=TRUTH["path_deg"],
        model_shaft=True,
        camera_rotation=rotation,
        left_handed=hand == "left",
        frame_starts_ms=starts_ms,
        contact_time_ms=14.5 * step_ns / 1e6 + renderer.EXPOSURE_MS,
    )
    if rotate:
        frames = frames[:, ::-1, ::-1]
    if mirror:
        frames = frames[:, :, ::-1]
    path = tmp_path / ("bound" if bound else "legacy")
    path.mkdir()
    raw = path / "frames.npz"
    np.savez(
        raw,
        frames=frames,
        pre_trigger_count=np.int32(15),
        sensor_timestamp_ns=1_000_000_000 + np.arange(22, dtype=np.int64) * step_ns,
        exposure_us=np.full(22, renderer.EXPOSURE_MS * 1000),
    )
    mode = _unproven_capture_mode(renderer.WIDTH, renderer.HEIGHT, len(frames))
    settings = mode["contexts"][0]["startup"]["settings"]
    settings.update(mirror_horizontal=mirror, rotate_180=rotate)
    mode["contexts"][0]["id"] = geometry_fingerprint(mode["contexts"][0]["startup"])
    (path / "metadata.json").write_text(
        json.dumps({"settings": settings, "capture_mode": mode}), encoding="utf-8"
    )
    aim = math.radians(aim_deg)
    horizontal = np.array(
        [[math.cos(aim), math.sin(aim), 0], [-math.sin(aim), math.cos(aim), 0], [0, 0, 1]]
    )
    rdf_to_lfu = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]])
    artifact = calibration_artifact(
        mode_profile(width=renderer.WIDTH, height=renderer.HEIGHT, mirror=mirror, rotate=rotate),
        matrix=[
            [renderer.FOCAL, 0, renderer.CENTRE[0]],
            [0, renderer.FOCAL, renderer.CENTRE[1]],
            [0, 0, 1],
        ],
        coefficients=dict.fromkeys(("k1", "k2", "p1", "p2", "k3"), 0.0),
    )
    model = build_calibrated_camera_model(
        artifact,
        camera_placement(
            optical_to_enclosure_lfu=(rdf_to_lfu @ rotation.T).tolist(),
            enclosure_to_target_lfu=horizontal.tolist(),
            reference_pose_deg={"pitch": 0.0, "roll": 0.0},
            camera_origin_lfu=[0.0, 0.0, 0.095],
            radar_origin_lfu=[0.0, 0.0, 0.095],
        ),
        observed_pitch_deg=0.0,
        observed_roll_deg=0.0,
    )
    rig = json.loads(
        (Path(__file__).resolve().parents[1] / "config/enclosure_v3_rig_geometry.json").read_text(
            encoding="utf-8"
        )
    )
    rig.update(iwr_offset_mm=[0.0, 0.0, 0.0], lens_height_above_floor_mm=renderer.LENS_HEIGHT_MM)
    start = {
        "session_uuid": "rendered-pose-session",
        "config": {
            "target_line": {"horizontal_offset_deg": aim_deg, "source": "synthetic_declared"},
            "rig_geometry": {
                "snapshot": {"parameters": rig},
                "lens": {"focal_px_by_arm": {"arm6": renderer.FOCAL}},
            },
            "scene": {
                "reference": "hitting_surface",
                "lens_height_used_m": renderer.LENS_HEIGHT_MM / 1000,
                "lens_height_used_source": "synthetic_declared",
                "ball_height_m": il.BALL_RADIUS_MM / 1000,
                "ball_height_basis": "synthetic_known_sphere",
            },
        },
    }
    shot = {
        "shot_number": 1,
        "club": "7-iron",
        "club_speed_mph": renderer.CLUB_SPEED / session.MPH_TO_MPS,
        "ball_range_m": float(np.linalg.norm(renderer.ball_centre())) / 1000,
        "ball_range_source": "iwr_post_impact",
        "ball_range_uncertainty_m": 0.03,
        "metrics": {
            "face_angle": {"value": 0.0, "status": "calculated"},
            "dynamic_loft": {"value": TRUTH["loft_deg"], "status": "calculated"},
            "attack_angle": {"value": TRUTH["attack_deg"], "status": "measured"},
        },
    }
    bind_test_angles(shot, raw)
    shot["metrics"]["face_angle"].update(value=aim_deg, frame="target_line")
    bind_test_range(shot, raw, start["session_uuid"])
    if bound:
        geometry = (
            replace(
                _context_kwargs()["geometry"],
                ball_horizontal_output_offset_deg=aim_deg,
                image_width_px=renderer.WIDTH,
                image_height_px=renderer.HEIGHT,
            )
            .with_calibrated_model(
                model.snapshot,
                {
                    "status": "unverified",
                    "reasons": ["synthetic candidate"],
                    "mode_profile_sha256": model.projection.mode_profile["sha256"],
                },
            )
            .snapshot()
        )
        context = {
            "schema": "openflight.camera.fusion_context",
            "version": 2,
            "available": True,
            "session_uuid": start["session_uuid"],
            "shot_number": 1,
            "capture_npz_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
            "geometry": geometry,
        }
        context["sha256"] = geometry_fingerprint(context)
        shot["camera_fusion_context"] = context
    # Exact rendered ball/contact/lie isolate pose consumption; detector accuracy is separate.
    monkeypatch.setattr(session, "_find_ball", lambda *_args: ball)
    monkeypatch.setattr(
        il,
        "find_contact",
        lambda *_a, **_k: il.ContactEstimate(
            "ok",
            "ok",
            contact_frame=15,
            last_rest_frame=14,
            source="synthetic_renderer",
            reference_frames=8,
        ),
    )
    monkeypatch.setattr(
        dynamic_lie,
        "estimate_dynamic_lie",
        lambda *_a, **_k: dynamic_lie.unavailable("synthetic fixed lie=0"),
    )
    clip = session.Clip("camera-rendered", path, "camera-rendered", run_dir=tmp_path)
    session.prepare_clip(
        clip,
        {tmp_path: session.RunRecord(start, {1: shot}, {clip.shot_id: 1}, {}, None)},
        {},
        session.Options(handedness=hand, contact_fraction=0.5),
    )
    assert clip.error is None, clip.error
    assert clip.prepared.contact.status == "ok", clip.prepared.contact.reason
    for name in ("face_angle", "dynamic_loft", "attack_angle"):
        assert clip.extra["angle_input_decisions"][name]["accepted"] is True, clip.extra[
            "angle_input_decisions"
        ]
        assert getattr(clip.face, name).evidence is not None
    assert clip.face.face_angle.value == 0.0
    assert clip.face.dynamic_loft.value == TRUTH["loft_deg"]
    assert clip.face.attack_angle.value == TRUTH["attack_deg"]
    orientation = ip.orientation_for_shot(
        clip.face,
        shot.get("collision_model"),
        club=clip.club,
        handedness=hand,
        target_line_offset_deg=session.target_line_offset_deg(start),
        lie=ip.shot_lie_input(clip.extra["dynamic_lie"], shot, clip.club),
    )
    assert orientation.values() == (0.0, TRUTH["loft_deg"], TRUTH["lie_deg"])
    assert orientation.origins["face_angle"] == ip.ORIGIN_CAPTURE
    assert orientation.origins["dynamic_loft"] == ip.ORIGIN_CAPTURE
    physical_ball = renderer.ball_centre() * ([-1, 1, 1] if hand == "left" else [1, 1, 1])
    assert clip.prepared.ball_range_mm == pytest.approx((rotation @ physical_ball)[2], abs=1e-9)
    assert clip.extra["range_input_decision"]["accepted"] is True
    assert clip.prepared.contact_time_basis is None  # Declared legacy exposure-end fraction.
    assert clip.prepared.contact_fraction == 0.5
    assert clip.prepared.contact_ms() == pytest.approx(
        14.5 * step_ns / 1e6 + renderer.EXPOSURE_MS, abs=1e-10
    )
    assert clip.prepared.frame_timestamps_ns == tuple(1_000_000_000 + np.arange(22) * step_ns)
    return clip, shot, start


def test_renderer_preflight_all_six_cases_without_placement(tmp_path, monkeypatch):
    cases = [
        (np.eye(3), "right", False, False, False),
        (np.eye(3), "right", False, False, True),
        (_camera_rotation(), "right", False, False, True),
        (_camera_rotation(), "right", True, True, True),
        (_camera_rotation(), "left", False, True, True),
        (_camera_rotation(), "left", True, False, True),
    ]
    for index, (rotation, hand, mirror, rotate, bound) in enumerate(cases):
        folder = tmp_path / str(index)
        folder.mkdir()
        _render_clip(
            folder,
            monkeypatch,
            rotation=rotation,
            hand=hand,
            mirror=mirror,
            rotate=rotate,
            bound=bound,
            aim_deg=0.0 if index < 2 else 11.0,
        )


def _place_and_record(tmp_path, clip, shot, start):
    result, orientation, _scene = ip.place_clip(clip, shot, start)
    report = {
        "truth": TRUTH,
        "capture_npz_sha256": clip.extra["capture_npz_sha256"],
        "optics": clip.extra["optics_input_decision"],
        "orientation": orientation.as_dict(),
        "result": result.as_dict(),
        "physical_qualified": False,
    }
    (tmp_path / "result.json").write_text(
        json.dumps(report, indent=2, allow_nan=False), encoding="utf-8"
    )
    assert result.status == "ok", result.reason
    assert result.height_status == "ok", result.height_reason
    assert result.impact_offset_mm == pytest.approx(TRUTH["offset_mm"], abs=3.0)
    assert result.impact_height_mm == pytest.approx(TRUTH["height_mm"], abs=3.0)
    assert result.label == il.EXPERIMENTAL_LABEL
    return result


def test_identity_pose_preserves_legacy_nominal_point_and_labels(tmp_path, monkeypatch):
    results = []
    for bound in (False, True):
        folder = tmp_path / str(bound)
        folder.mkdir()
        clip, shot, start = _render_clip(
            folder, monkeypatch, rotation=np.eye(3), bound=bound, aim_deg=0.0
        )
        results.append(_place_and_record(folder, clip, shot, start))
    before, after = (r.as_dict() for r in results)
    for key in (
        "status",
        "reason",
        "label",
        "handedness",
        "impact_offset_mm",
        "height_status",
        "height_reason",
        "impact_height_mm",
        "contact_frame",
        "last_rest_frame",
    ):
        assert before[key] == after[key], key


@pytest.mark.parametrize(
    "hand,mirror,rotate",
    [
        ("right", False, False),
        ("right", True, True),
        ("left", False, True),
        ("left", True, False),
    ],
)
def test_compound_pose_recovers_fixed_strike_through_saved_orientation(
    tmp_path, monkeypatch, hand, mirror, rotate
):
    clip, shot, start = _render_clip(
        tmp_path, monkeypatch, rotation=_camera_rotation(), hand=hand, mirror=mirror, rotate=rotate
    )
    result = _place_and_record(tmp_path, clip, shot, start)
    provenance = result.diagnostics["camera"]["tilt"]["provenance"]
    assert provenance["analysis_flipped"] == (hand == "left")
    assert provenance["target_line_offset_deg"] == 11.0
    assert provenance["source"] == "recorded_calibrated_placement"
