"""The verified camera pose must reach placement in its actual analysis frame."""

import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from openflight.camera import (
    impact_location as il,
    impact_placement as ip,
    impact_session as session,
)
from openflight.camera.calibrated_projection import build_calibrated_camera_model
from openflight.rig_geometry import geometry_fingerprint
from tests.camera_helpers import calibration_artifact, camera_placement, mode_profile
from tests.impact_range_fixtures import bind_test_range
from tests.test_camera_fusion_processing import _context_kwargs
from tests.test_impact_optics import _unproven_capture_mode


def _rotation():
    yaw, pitch, roll = np.deg2rad([4.0, 7.0, -3.0])
    cy, sy = np.cos(yaw), np.sin(yaw)
    cp, sp = np.cos(pitch), np.sin(pitch)
    cr, sr = np.cos(roll), np.sin(roll)
    return (
        np.array([[cr, sr, 0], [-sr, cr, 0], [0, 0, 1]])
        @ np.array([[1, 0, 0], [0, cp, sp], [0, -sp, cp]])
        @ np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    )


def _bound_clip(tmp_path, monkeypatch, hand, *, frozen_aim=11.0):
    width, height, count = 96, 64, 20
    path = tmp_path / "camera-test"
    path.mkdir()
    raw = path / "frames.npz"
    np.savez(
        raw,
        frames=np.zeros((count, height, width), dtype=np.uint8),
        sensor_timestamp_ns=1_000_000_000 + np.arange(count, dtype=np.int64) * 4_000_000,
        exposure_us=np.full(count, 300.0),
        pre_trigger_count=np.int32(11),
    )
    metadata = {
        "settings": {"mirror_horizontal": False, "rotate_180": False},
        "capture_mode": _unproven_capture_mode(width, height, count),
    }
    (path / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
    artifact = calibration_artifact(
        mode_profile(width=width, height=height),
        matrix=[[130, 0, 47.5], [0, 130, 31.5], [0, 0, 1]],
        coefficients=dict.fromkeys(("k1", "k2", "p1", "p2", "k3"), 0.0),
    )
    aim = np.deg2rad(11.0)
    horizontal = np.array(
        [[np.cos(aim), np.sin(aim), 0], [-np.sin(aim), np.cos(aim), 0], [0, 0, 1]]
    )
    rdf_to_lfu = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]])
    model = build_calibrated_camera_model(
        artifact,
        camera_placement(
            optical_to_enclosure_lfu=(rdf_to_lfu @ _rotation().T).tolist(),
            enclosure_to_target_lfu=horizontal.tolist(),
            reference_pose_deg={"pitch": 0.0, "roll": 0.0},
        ),
        observed_pitch_deg=0.0,
        observed_roll_deg=0.0,
    )
    geometry = (
        replace(
            _context_kwargs()["geometry"],
            ball_horizontal_output_offset_deg=frozen_aim,
            image_width_px=width,
            image_height_px=height,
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
        "session_uuid": "pose-session",
        "shot_number": 1,
        "capture_npz_sha256": hashlib.sha256(raw.read_bytes()).hexdigest(),
        "geometry": geometry,
    }
    context["sha256"] = geometry_fingerprint(context)
    shot = {
        "shot_number": 1,
        "club": "7-iron",
        "camera_fusion_context": context,
        "ball_range_m": 1.5,
        "ball_range_uncertainty_m": 0.03,
        "ball_range_source": "iwr_post_impact",
    }
    bind_test_range(shot, raw, "pose-session")
    start = {
        "session_uuid": "pose-session",
        "config": {"target_line": {"horizontal_offset_deg": 11.0, "source": "synthetic_declared"}},
    }
    run = session.RunRecord(start, {1: shot}, {"camera-test": 1}, {}, None)
    clip = session.Clip("camera-test", path, "camera-test", run_dir=tmp_path)
    # This zero-solver regression isolates the pose handoff, not resting-ball detection.
    monkeypatch.setattr(session, "_find_ball", lambda *_args: il.RestingBall(45, 34, 3.7))
    session.prepare_clip(clip, {tmp_path: run}, {}, session.Options(range_m=1.5, handedness=hand))
    assert clip.error is None
    assert clip.prepared is not None
    return clip, shot, start, model


@pytest.mark.parametrize("hand", ["right", "left"])
def test_verified_pose_reaches_actual_place_clip_before_any_solver(tmp_path, monkeypatch, hand):
    clip, shot, start, model = _bound_clip(tmp_path, monkeypatch, hand)
    calls = []

    def observe(prepared, orientation, **kwargs):
        calls.append((prepared, orientation, kwargs))
        return ip.ImpactPlacement("rejected", "pose_handoff_observer")

    monkeypatch.setattr(ip, "place_impact", observe)
    result, _orientation, _scene = ip.place_clip(clip, shot, start)
    assert result.reason == "pose_handoff_observer"
    assert len(calls) == 1
    tilt = calls[0][2].get("tilt")
    assert tilt is not None, "verified camera pose is dropped before placement"
    reflection = np.diag([-1.0, 1.0, 1.0]) if hand == "left" else np.eye(3)
    np.testing.assert_allclose(
        tilt.level_to_camera, reflection @ _rotation() @ reflection, atol=1e-12
    )
    assert tilt.provenance["model_sha256"] == model.snapshot["sha256"]
    assert tilt.provenance["physical_qualified"] is False
    assert "assumed" in tilt.pitch.source
    assert tilt.pitch.sigma == tilt.roll.sigma == ip.CAMERA_TILT_SIGMA_DEG
    assert clip.extra["optics_input_decision"]["placement_model_sha256"] == model.snapshot["sha256"]


@pytest.mark.parametrize(
    "change",
    [
        "session",
        "shot",
        "capture",
        "lost_model",
        "lost_model_and_receipt",
        "lost_receipt",
        "lost_model_receipt",
        "frame",
        "camera",
        "flip",
        "lost_aim",
        "bool_aim",
        "nan_aim",
        "changed_aim",
        "lost_aim_receipt",
        "invalid_snapshot",
    ],
)
def test_bound_pose_failures_refuse_without_running_placement(tmp_path, monkeypatch, change):
    clip, shot, start, _model = _bound_clip(tmp_path, monkeypatch, "right")
    decision = clip.extra["optics_input_decision"]
    target = start["config"]["target_line"]
    if change == "session":
        start["session_uuid"] = "another-session"
    elif change == "shot":
        clip.shot_number = 2
    elif change == "capture":
        clip.extra["capture_npz_sha256"] = "b" * 64
    elif change == "lost_model":
        shot["camera_fusion_context"] = {}
    elif change == "lost_model_and_receipt":
        shot["camera_fusion_context"] = {}
        clip.extra.pop("optics_input_decision")
    elif change == "lost_receipt":
        clip.extra.pop("optics_input_decision")
    elif change == "lost_model_receipt":
        decision.pop("placement_model_sha256")
    elif change == "frame":
        decision["coordinate_frame"] = "world_levelled"
    elif change == "camera":
        clip.prepared = replace(
            clip.prepared, camera=replace(clip.prepared.camera, source="nominal")
        )
    elif change == "flip":
        clip.prepared = replace(clip.prepared, flipped=True)
    elif change == "lost_aim":
        target.pop("horizontal_offset_deg")
    elif change == "bool_aim":
        target["horizontal_offset_deg"] = True
    elif change == "nan_aim":
        target["horizontal_offset_deg"] = float("nan")
    elif change == "changed_aim":
        target["horizontal_offset_deg"] = 12.0
    elif change == "lost_aim_receipt":
        decision.pop("placement_aim")
    else:
        shot["camera_fusion_context"]["geometry"]["parameters"]["calibrated_model_snapshot"][
            "placement"
        ]["optical_to_enclosure_lfu"][0][0] = 2.0

    def forbidden(*_args, **_kwargs):
        pytest.fail("bound pose failure must refuse before placement")

    monkeypatch.setattr(ip, "place_impact", forbidden)
    result, _orientation, _scene = ip.place_clip(clip, shot, start)
    assert result.status == "rejected"
    assert result.reason.startswith("calibrated_pose:")


def test_live_job_passes_its_actual_session_identity_to_pose_verification(tmp_path, monkeypatch):
    from openflight.camera import impact_live as live

    clip, shot, start, model = _bound_clip(tmp_path, monkeypatch, "right")
    contact = replace(
        clip.prepared.contact,
        status="ok",
        reason="synthetic_pose_handoff",
        last_rest_frame=14,
        contact_frame=15,
    )
    monkeypatch.setattr(il, "find_contact", lambda *_args, **_kwargs: contact)
    seen = []

    def observe(_prepared, _orientation, **kwargs):
        seen.append(kwargs["tilt"])
        return ip.ImpactPlacement("rejected", "pose_handoff_observer")

    monkeypatch.setattr(ip, "place_impact", observe)
    job = {
        "job_id": 1,
        "session_uuid": start["session_uuid"],
        "shot_number": 1,
        "clip_path": str(clip.path),
        "shot": shot,
        "start": start["config"],
        "handedness": "right",
    }
    reading = live.LiveAnalyser().analyse(job)
    assert reading["status"] == "rejected"
    assert reading["reason_code"] == "pose_handoff_observer"
    assert len(seen) == 1
    assert seen[0].provenance["model_sha256"] == model.snapshot["sha256"]


def test_full_base_rotation_is_shared_by_nominal_and_uncertainty_geometry():
    base = _rotation()
    inputs = SimpleNamespace(pitch=0.0, roll=0.0)
    placer = SimpleNamespace(level_to_camera=tuple(map(tuple, base)))
    np.testing.assert_allclose(ip._Placer.rotation(placer, inputs), base, atol=1e-15)
    inputs.pitch, inputs.roll = 1.0, -1.0
    np.testing.assert_allclose(
        ip._Placer.rotation(placer, inputs), ip._level_to_camera(1.0, -1.0) @ base, atol=1e-15
    )
    placer.level_to_camera = None
    np.testing.assert_array_equal(
        ip._Placer.rotation(placer, inputs), ip._level_to_camera(1.0, -1.0)
    )
    assert ip.CameraTilt.level().as_dict() == {
        "pitch": ip.CameraTilt.level().pitch.as_dict(),
        "roll": ip.CameraTilt.level().roll.as_dict(),
    }


@pytest.mark.parametrize(
    "bad",
    [
        np.zeros((3, 3)),
        np.eye(2),
        [[1, 0], [0, 1, 0]],
        [[True, 0, 0], [0, 1, 0], [0, 0, 1]],
        np.diag([-1, 1, 1]),
        np.full((3, 3), np.nan),
    ],
)
def test_direct_invalid_base_pose_refuses_before_solving(tmp_path, monkeypatch, bad):
    clip, _shot, _start, _model = _bound_clip(tmp_path, monkeypatch, "right")
    prepared = replace(
        clip.prepared,
        contact=replace(
            clip.prepared.contact,
            status="ok",
            reason="synthetic",
            last_rest_frame=14,
            contact_frame=15,
        ),
    )
    tilt = ip.CameraTilt(ip.CameraTilt.level().pitch, ip.CameraTilt.level().roll, bad)

    def forbidden(*_args, **_kwargs):
        pytest.fail("invalid direct pose must refuse before solving")

    monkeypatch.setattr(ip._Placer, "solve", forbidden)
    result = ip.place_impact(
        prepared,
        ip.orientation_priors("7-iron"),
        scene=ip.SceneHeights.from_face_inputs(clip.face),
        tilt=tilt,
    )
    assert result.status == "rejected"
    assert result.reason == "invalid_camera_pose_rotation"


def test_direct_base_pose_copies_the_input_before_any_solver(tmp_path, monkeypatch):
    clip, _shot, _start, _model = _bound_clip(tmp_path, monkeypatch, "right")
    prepared = replace(
        clip.prepared,
        contact=replace(
            clip.prepared.contact,
            status="ok",
            reason="synthetic",
            last_rest_frame=14,
            contact_frame=15,
        ),
    )
    matrix = _rotation()
    placer = ip._Placer(prepared, ip.ClubModel.for_club("7-iron"), level_to_camera=matrix)
    matrix[:] = 0
    np.testing.assert_allclose(placer.level_to_camera, _rotation(), atol=1e-15)
    assert isinstance(placer.level_to_camera, tuple)


def test_preparation_cannot_rebind_a_different_frozen_capture_aim(tmp_path, monkeypatch):
    clip, shot, start, _model = _bound_clip(tmp_path, monkeypatch, "right", frozen_aim=0.0)

    def forbidden(*_args, **_kwargs):
        pytest.fail("stale session aim must refuse before placement")

    monkeypatch.setattr(ip, "place_impact", forbidden)
    result, _orientation, _scene = ip.place_clip(clip, shot, start)
    assert result.status == "rejected"
    assert "capture target-line offset" in result.reason


def test_pose_diagnostics_copy_the_direct_callers_matrix():
    matrix = _rotation()
    tilt = ip.CameraTilt(ip.CameraTilt.level().pitch, ip.CameraTilt.level().roll, matrix)
    report = tilt.as_dict()
    expected = np.asarray(report["level_to_camera"]).copy()
    matrix[:] = 0.0
    np.testing.assert_array_equal(report["level_to_camera"], expected)
    json.dumps(report, allow_nan=False)
