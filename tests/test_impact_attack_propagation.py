"""The placement must retain the collision model's labelled attack input."""

import json
from types import SimpleNamespace

import pytest

pytest.importorskip("cv2")

from test_impact_angle_evidence import independent_shot, read_bound  # noqa: E402

from openflight.camera import (  # noqa: E402
    impact_location as il,
    impact_placement as ip,
)


@pytest.mark.parametrize("attack", [-8.65, 5.24, -2.24])
@pytest.mark.parametrize("frame_field", [{}, {"frame": None}])
@pytest.mark.parametrize("handedness", ["right", "left"])
def test_place_clip_forwards_collision_attack_instead_of_category_prior(
    monkeypatch, attack, frame_field, handedness
):
    captured = {}

    def capture(_shot, _orientation, **kwargs):
        captured.update(kwargs)
        return ip.ImpactPlacement("rejected", "boundary_only")

    monkeypatch.setattr(ip, "place_impact", capture)
    monkeypatch.setattr(ip, "_clip_camera_tilt", lambda *_args: None)
    clip = SimpleNamespace(
        face=il.FaceInputs.priors("7-iron"),
        club="7-iron",
        handedness=handedness,
        extra={},
        prepared=object(),
    )
    entry = {
        "value": attack,
        "label": "estimated",
        "source": "camera_fused_chained",
        "reason": "camera confidence tier low, not high (experimental)",
        "experimental": True,
        **frame_field,
    }
    placement, _, _ = ip.place_clip(
        clip,
        {"collision_model": {"inputs": {"attack_angle": entry}}},
        {"config": {"target_line": {"horizontal_offset_deg": 11.0}}},
    )
    supplied = captured["attack_angle"]
    assert supplied.value == pytest.approx(attack)
    assert supplied.sigma == ip.ANGLE_SIGMA_BY_STATUS["estimated"]
    assert supplied.source.startswith("estimated")
    assert "experimental" in supplied.source
    assert entry["reason"] in supplied.source
    provenance = placement.diagnostics["attack_angle_provenance"]
    assert provenance["origin"] == "collision_input"
    assert provenance["label"] == "estimated"
    assert provenance["reason"] is None
    assert provenance["input"] == entry


def test_admitted_capture_attack_retains_priority_and_lineage(monkeypatch):
    shot = independent_shot()
    metric = shot["metrics"].pop("face_angle")
    metric.update(value=-10.0, source="synthetic-independent-head-velocity")
    metric["evidence"].update(
        reference_point="club_head_velocity", observation_ids=["camera/frame-12/head-velocity"]
    )
    shot["metrics"]["attack_angle"] = metric
    face, decisions = read_bound(shot)
    assert decisions["attack_angle"]["accepted"]
    assert face.attack_angle.evidence is not None
    shot["collision_model"] = {
        "inputs": {"attack_angle": {"value": 5.24, "label": "estimated", "experimental": True}}
    }
    captured = {}

    def capture(_shot, _orientation, **kwargs):
        captured.update(kwargs)
        return ip.ImpactPlacement("rejected", "boundary_only")

    monkeypatch.setattr(ip, "place_impact", capture)
    monkeypatch.setattr(ip, "_clip_camera_tilt", lambda *_args: None)
    clip = SimpleNamespace(
        face=face, club="7-iron", handedness="right", extra={}, prepared=object()
    )
    placement, _, _ = ip.place_clip(clip, shot, {})
    selected = captured["attack_angle"]
    provenance = placement.diagnostics["attack_angle_provenance"]
    assert selected is face.attack_angle
    assert selected.value == -10.0 and selected.sigma == 3.5
    assert provenance["origin"] == ip.ORIGIN_CAPTURE
    assert provenance["label"] == "measured"
    assert provenance["input"]["evidence"]["capture_npz_sha256"] == "a" * 64
    json.dumps(provenance, allow_nan=False)


def test_raw_angle_status_and_source_do_not_replace_capture_evidence():
    shot = {
        "shot_number": 1,
        "metrics": {
            "attack_angle": {
                "value": -12.0,
                "status": "measured",
                "source": "registered-head-velocity",
                "unit": "deg",
                "frame": "unit_boresight",
            }
        },
    }
    face, decisions = read_bound(shot)
    assert not decisions["attack_angle"]["accepted"]
    selected, provenance = ip._shot_attack_angle(face, shot)
    assert selected is face.attack_angle
    assert selected.source == il.PRIOR_ATTACK
    assert provenance["origin"] == ip.ORIGIN_PRIOR


@pytest.mark.parametrize(
    "entry,reason",
    [
        (None, "not_recorded_on_this_shot"),
        ({}, "not_recorded_on_this_shot"),
        ({"value": None, "label": "estimated", "reason": "withheld"}, "withheld"),
        ({"value": True, "label": "measured"}, "invalid_value"),
        ({"value": float("nan"), "label": "estimated"}, "invalid_value"),
        ({"value": float("inf"), "label": "calculated"}, "invalid_value"),
        ({"value": "bad", "label": "measured"}, "invalid_value"),
        ({"value": -8.0, "label": "unknown"}, "status_unknown"),
        ({"value": -8.0, "label": "withheld"}, "status_withheld"),
        ({"value": -8.0}, "status_None"),
    ],
)
def test_unavailable_collision_attack_keeps_exact_fallback_and_reason(entry, reason):
    face = il.FaceInputs.priors("7-iron")
    selected, provenance = ip._shot_attack_angle(
        face, {"collision_model": {"inputs": {"attack_angle": entry}}}
    )
    assert selected is face.attack_angle
    assert provenance["origin"] == ip.ORIGIN_PRIOR
    assert provenance["reason"] == reason
    if reason == "invalid_value":
        assert provenance["input"]["value"] is None
    json.dumps(provenance, allow_nan=False)


def test_missing_collision_retains_explicit_face_fallback():
    given = il.Labelled(-7.0, 1.0, "research_override")
    face = il.FaceInputs.priors("7-iron").with_changes(attack_angle=given)
    selected, provenance = ip._shot_attack_angle(face, {})
    assert selected is given
    assert provenance["origin"] == ip.ORIGIN_GIVEN


@pytest.mark.parametrize("label", ["measured", "calculated", "model_geometry"])
def test_collision_label_and_assumed_sigma_are_preserved(label):
    face = il.FaceInputs.priors("7-iron")
    selected, provenance = ip._shot_attack_angle(
        face,
        {
            "collision_model": {
                "inputs": {
                    "attack_angle": {
                        "value": -8.0,
                        "label": label,
                        "source": "synthetic_selected_input",
                        "frame": None,
                    }
                }
            }
        },
    )
    assert selected.value == -8.0
    assert selected.sigma == ip.ANGLE_SIGMA_BY_STATUS[label]
    assert provenance["label"] == label
    assert selected.source.startswith(label)


def test_capture_sounding_source_without_evidence_does_not_gain_priority():
    face = il.FaceInputs.priors("7-iron").with_changes(
        attack_angle=il.Labelled(-12.0, 1.0, "registered-head-velocity")
    )
    selected, provenance = ip._shot_attack_angle(
        face,
        {
            "collision_model": {
                "inputs": {
                    "attack_angle": {
                        "value": -8.0,
                        "label": "estimated",
                        "source": "synthetic_selected_input",
                    }
                }
            }
        },
    )
    assert selected.value == -8.0
    assert provenance["origin"] == "collision_input"


@pytest.mark.parametrize("frame", ["unit_boresight", "target_line", "bogus", 0, False])
def test_non_null_collision_attack_frame_keeps_fallback(frame):
    face = il.FaceInputs.priors("7-iron")
    selected, provenance = ip._shot_attack_angle(
        face,
        {
            "collision_model": {
                "inputs": {
                    "attack_angle": {
                        "value": -8.0,
                        "label": "estimated",
                        "source": "synthetic_selected_input",
                        "frame": frame,
                    }
                }
            }
        },
    )
    assert selected is face.attack_angle
    assert provenance["reason"] == "invalid_vertical_frame"
    json.dumps(provenance, allow_nan=False)


def test_session_caller_forwards_selected_collision_attack(tmp_path, monkeypatch):
    from test_camera_impact_placement import write_session

    root = write_session(tmp_path)
    path = next(root.rglob("*.jsonl"))
    events = [json.loads(line) for line in path.read_text().splitlines()]
    events[-1].get("metrics", {}).pop("attack_angle", None)
    events[-1].setdefault("collision_model", {}).setdefault("inputs", {})["attack_angle"] = {
        "value": -8.65,
        "label": "estimated",
        "source": "synthetic_collision_input",
    }
    path.write_text("\n".join(json.dumps(event) for event in events) + "\n")
    selected = []

    def capture(_shot, _orientation, **kwargs):
        selected.append(kwargs["attack_angle"])
        return ip.ImpactPlacement("rejected", "boundary_only")

    monkeypatch.setattr(ip, "place_impact", capture)
    ip.analyse_session(root)
    assert len(selected) == 1
    assert selected[0].value == -8.65
    assert selected[0].source.startswith("estimated")


def test_live_caller_forwards_selected_collision_attack(tmp_path, monkeypatch):
    from test_impact_live import Session

    from openflight.camera import impact_live

    job = Session(tmp_path).job()
    job["shot"].get("metrics", {}).pop("attack_angle", None)
    job["shot"].setdefault("collision_model", {}).setdefault("inputs", {})["attack_angle"] = {
        "value": 5.24,
        "label": "estimated",
        "source": "synthetic_collision_input",
    }
    selected = []

    def capture(_shot, _orientation, **kwargs):
        selected.append(kwargs["attack_angle"])
        return ip.ImpactPlacement("rejected", "boundary_only")

    monkeypatch.setattr(ip, "place_impact", capture)
    reading = impact_live.LiveAnalyser().analyse(job)
    assert len(selected) == 1 and selected[0].value == 5.24
    diagnostic = reading["routes"][impact_live.PLACEMENT]["diagnostics"]
    assert diagnostic["attack_angle_provenance"]["origin"] == "collision_input"
