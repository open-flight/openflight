"""Known-answer capture corroboration, without physical timing claims."""

import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pytest

from openflight import strike_corroboration as policy

IDENTITY = {
    "event_id": "event-1",
    "arm_id": "arm-1",
    "host_boot": "boot-1",
    "capture_id": "ops-1",
    "expected_iwr_sha256": hashlib.sha256(b"owned raw").hexdigest(),
}


def selected(**changes):
    values = dict(
        speed_ms=30.0,
        slope_bins=100.0,
        intercept_bins=20.0,
        rms_bins=0.1,
        n_inliers=40,
        t_first=0.01,
        t_last=0.04,
        low_confidence=False,
        ambiguity=None,
        quad_bins=None,
    )
    values.update(changes)
    return SimpleNamespace(
        status="selected",
        track=SimpleNamespace(**values),
        scope="window",
        capture_sha256=hashlib.sha256(b"owned raw").hexdigest(),
        diagnostics={"configured_tee_required": False, "impact_time_used": False},
    )


def extract(monkeypatch, result=None):
    monkeypatch.setattr(
        policy, "extract_moving_ball_range_track", lambda *_a, **_k: result or selected()
    )


def test_pending_and_legacy_contract():
    candidate = SimpleNamespace(strike_corroboration=policy.pending(IDENTITY))
    assert policy.required(candidate) and not policy.accepted(candidate)
    assert policy.accepted(SimpleNamespace(strike_corroboration=None))
    assert not policy.required(SimpleNamespace(strike_corroboration=None))


def test_independent_raw_support_can_corroborate_without_camera(monkeypatch):
    extract(monkeypatch)
    evidence = policy.iwr_evidence(b"owned raw", IDENTITY, 30.0 * policy.MPH_PER_MS)
    result = policy.decide(IDENTITY, [evidence])
    assert result["status"] == "corroborated"
    assert not result["physical_timing_qualified"]
    assert evidence["ops_consistency"]["selection_used_ops"] is False
    assert (
        evidence["support"]["coordinates"]
        == "aggregate fitted range walk; not raw point coordinates"
    )


@pytest.mark.parametrize(
    "changes",
    [
        dict(low_confidence=True),
        dict(ambiguity={"other": 1}),
        dict(speed_ms=-30.0),
        dict(slope_bins=-100.0),
        dict(n_inliers=2),
        dict(rms_bins=99.0),
        dict(t_last=0.011),
        dict(t_first=float("nan")),
    ],
)
def test_weak_or_invalid_raw_track_is_unconfirmed(monkeypatch, changes):
    extract(monkeypatch, selected(**changes))
    evidence = policy.iwr_evidence(b"owned raw", IDENTITY, 30.0 * policy.MPH_PER_MS)
    assert policy.decide(IDENTITY, [evidence])["status"] == "unconfirmed"


def test_ops_disagreement_or_identity_change_cannot_corroborate(monkeypatch):
    extract(monkeypatch)
    weak = policy.iwr_evidence(b"owned raw", IDENTITY, 10.0)
    assert policy.decide(IDENTITY, [weak])["status"] == "unconfirmed"
    strong = policy.iwr_evidence(b"owned raw", IDENTITY, 30.0 * policy.MPH_PER_MS)
    assert policy.decide({**IDENTITY, "event_id": "other"}, [strong])["status"] == "unconfirmed"


def test_static_lock_or_fake_club_flag_is_not_evidence():
    result = policy.decide(
        IDENTITY,
        [{"status": "accepted", "club_speed_mph": 66, "ball_speed_mph": 70, "identity": IDENTITY}],
    )
    assert result["status"] == "unconfirmed"


def test_bad_raw_digest_and_parser_failure_are_retained_refusals(monkeypatch):
    result = selected()
    result.capture_sha256 = "0" * 64
    extract(monkeypatch, result)
    assert policy.iwr_evidence(b"owned raw", IDENTITY, 67.0)["status"] != "supported"

    def fail(*_a, **_k):
        raise ValueError("bad packet")

    monkeypatch.setattr(policy, "extract_moving_ball_range_track", fail)
    assert policy.iwr_evidence(b"owned raw", IDENTITY, 67.0)["status"] == "unavailable"


def test_record_does_not_alias_mutable_inputs(monkeypatch):
    extract(monkeypatch)
    identity = dict(IDENTITY)
    result = policy.pending(identity)
    identity["event_id"] = "changed"
    assert result["identity"] == IDENTITY


@pytest.mark.parametrize("contract", [None, {}, {"status": "corroborated"}, "corroborated"])
def test_native_marker_cannot_be_removed_with_contract(contract):
    shot = SimpleNamespace(native_strike_required=True, strike_corroboration=contract)
    assert policy.required(shot)
    assert not policy.accepted(shot)
    shot = SimpleNamespace(extras={"native_sensor_timing": {}}, strike_corroboration=contract)
    assert policy.required(shot) and not policy.accepted(shot)


def test_expected_raw_digest_and_missing_identity_refuse(monkeypatch):
    extract(monkeypatch)
    wrong = {**IDENTITY, "expected_iwr_sha256": "0" * 64}
    assert policy.iwr_evidence(b"owned raw", wrong, 67.0)["reason"] == "owned_iwr_digest_mismatch"
    assert (
        policy.iwr_evidence(b"owned raw", {}, 67.0)["reason"] == "own_capture_identity_incomplete"
    )


def test_fresh_replay_identity_and_final_acceptance(monkeypatch):
    extract(monkeypatch)
    identity = {
        "session_uuid": "session",
        "shot_number": 1,
        "ops_capture_sha256": "1" * 64,
        "expected_iwr_sha256": IDENTITY["expected_iwr_sha256"],
    }
    evidence = policy.iwr_evidence(b"owned raw", identity, 30.0 * policy.MPH_PER_MS)
    shot = SimpleNamespace(strike_corroboration=policy.decide(identity, [evidence]))
    assert policy.accepted(shot)


def test_refused_nonfinite_fits_and_diagnostics_remain_strict_json(monkeypatch):
    result = selected(t_first=float("nan"), rms_bins=float("inf"))
    result.diagnostics = {"nan": np.float64("nan"), "nested": [float("inf"), object()]}
    extract(monkeypatch, result)
    evidence = policy.iwr_evidence(b"owned raw", IDENTITY, np.float64(67.0))
    assert evidence["status"] == "refused"
    json.dumps(evidence, allow_nan=False)
    json.dumps(policy.decide(IDENTITY, [evidence]), allow_nan=False)


def test_numpy_scalar_support_serializes_without_changing_policy(monkeypatch):
    extract(monkeypatch, selected(n_inliers=np.int64(40), speed_ms=np.float64(30.0)))
    evidence = policy.iwr_evidence(b"owned raw", IDENTITY, np.float64(30.0 * policy.MPH_PER_MS))
    assert policy.decide(IDENTITY, [evidence])["status"] == "corroborated"
    json.dumps(evidence, allow_nan=False)


@pytest.mark.parametrize(
    "section,key,value",
    [
        (None, "selector_status", "rejected_track_quality"),
        ("ops_consistency", "ops_speed_mph", None),
        ("ops_consistency", "ops_speed_mph", -1),
    ],
)
def test_malformed_supported_record_cannot_bypass_primitive(monkeypatch, section, key, value):
    extract(monkeypatch)
    evidence = policy.iwr_evidence(b"owned raw", IDENTITY, 30.0 * policy.MPH_PER_MS)
    (evidence if section is None else evidence[section])[key] = value
    assert policy.decide(IDENTITY, [evidence])["status"] == "unconfirmed"


def camera_inputs():
    from openflight.camera.swing_tilt import resting_ball_px
    from tests.camera_fallback_scene import render_scene

    scene = render_scene(width=640, height=400, focal_px=1000.0, pre_frames=18, post_frames=10)
    archive = {
        "frames": scene.frames,
        "sensor_timestamp_ns": scene.sensor_timestamp_ns,
        "host_timestamp_ns": scene.sensor_timestamp_ns.copy(),
        "exposure_us": np.full(len(scene.frames), scene.exposure_us),
        "pre_trigger_count": np.int32(scene.first_post_index),
        "_capture_npz_sha256": "c" * 64,
    }
    rest = resting_ball_px(
        scene.frames, trigger_index=scene.first_post_index - 1, box_px=(0, 0, 640, 400)
    )
    assert rest is not None
    identity = {key: value for key, value in IDENTITY.items() if key != "expected_iwr_sha256"}
    identity["expected_camera_sha256"] = "c" * 64
    return archive, identity, rest


def test_actual_rest_and_departing_pixels_corroborate_without_iwr_or_model_contact():
    archive, identity, rest = camera_inputs()
    evidence = policy.camera_evidence(archive, identity, rest)
    assert evidence["status"] == "supported", evidence
    assert len(evidence["track"]) >= 3
    assert policy.decide(identity, [evidence])["status"] == "corroborated"
    assert evidence["model_contact_used"] is False
    json.dumps(evidence, allow_nan=False)


@pytest.mark.parametrize("fill", [0, 255])
def test_camera_unusable_pixels_are_unavailable_not_absence(fill):
    archive, identity, rest = camera_inputs()
    archive["frames"] = np.full_like(archive["frames"], fill)
    evidence = policy.camera_evidence(archive, identity, rest)
    assert evidence["status"] != "supported"
    assert policy.decide(identity, [evidence])["status"] == "unconfirmed"


def test_static_ball_wrong_rest_hash_and_clock_do_not_corroborate():
    archive, identity, rest = camera_inputs()
    assert (
        policy.camera_evidence(archive, {**identity, "expected_camera_sha256": "d" * 64}, rest)[
            "status"
        ]
        != "supported"
    )
    assert (
        policy.camera_evidence(archive, identity, {**rest, "x_px": rest["x_px"] + 1})["status"]
        != "supported"
    )
    stamps = archive["sensor_timestamp_ns"].copy()
    archive["sensor_timestamp_ns"] = np.zeros_like(stamps)
    assert policy.camera_evidence(archive, identity, rest)["status"] != "supported"
    archive["sensor_timestamp_ns"] = stamps
    archive["frames"] = np.repeat(archive["frames"][:1], len(stamps), axis=0)
    assert policy.camera_evidence(archive, identity, rest)["status"] != "supported"


@pytest.mark.parametrize("digest", [None, "", "invalid", "z" * 64])
def test_camera_consumer_requires_actual_camera_digest_even_with_valid_iwr_identity(digest):
    archive, identity, rest = camera_inputs()
    evidence = policy.camera_evidence(archive, identity, rest)
    assert evidence["status"] == "supported"
    identity = {**IDENTITY, "expected_camera_sha256": digest}
    evidence.update(identity=identity, capture_sha256=digest)
    decision = policy.decide(identity, [evidence])
    assert decision["status"] == "unconfirmed"
    decision["status"] = "corroborated"
    assert not policy.accepted(SimpleNamespace(strike_corroboration=decision))
