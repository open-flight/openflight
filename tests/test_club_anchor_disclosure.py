"""Applied IWR model-anchor shifts follow only selected club outputs."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from every_metric import fusion_shot
from test_surface_height_wiring import _kiosk

from openflight import server, shot_metrics, shot_models
from openflight.iwr6843 import runtime
from openflight.iwr6843.club import ClubPathResult

kiosk = _kiosk


def _publish(kiosk, monkeypatch, correction=None, impact=0.05):
    kiosk.iwr.horizontal_phase_reference_rad = 0.0
    if correction is None:
        correction = kiosk.iwr.club_impact_correction_s
    measurement = SimpleNamespace(impact_t_s=impact, tdm_sign_used=1, horizontal_deg=None)
    monkeypatch.setattr(runtime, "prepare_lcmf_capture", lambda *_args, **_kw: None)
    monkeypatch.setattr(runtime, "estimate_lcmf_v1", lambda *_args, **_kw: measurement)
    monkeypatch.setattr(runtime, "ops_guided_measurement", lambda *_args, **_kw: measurement)
    seen = {}

    def estimate(*_args, impact_t_s, **_kw):
        seen["impact"] = impact_t_s
        return ClubPathResult(
            status="accepted",
            path_deg=2.0,
            candidate_attack_angle_deg=-4.5,
            attack_angle_status="accepted",
            confidence=0.9,
            n_frames=6,
            club_path_frame="target_line",
        )

    monkeypatch.setattr(runtime, "estimate_club_path", estimate)
    _, club = runtime.process_raw_capture(
        b"",
        kiosk.iwr.calibration,
        ball_speed_mph=120.0,
        club="7-iron",
        club_speed_mph=85.0,
        net_range_m=None,
        tx_order="normal",
        tdm_sign_policy="positive",
        azimuth_offset_deg=0.0,
        horizontal_phase_reference_rad=None,
        club_window_policy=runtime.ClubWindowPolicy(),
        club_impact_correction_s=correction,
    )
    shot = fusion_shot(club_path_deg=None, club_angle_deg=None)
    shot.experimental_fused_club_path_deg = None
    shot.experimental_fused_attack_angle_deg = None
    result = runtime.IWR6843ShotResult(
        capture=SimpleNamespace(valid=True, sequence=1, raw=None),
        measurement=None,
        club_path=club,
    )
    monkeypatch.setattr(kiosk.iwr, "process_shot", lambda **_kw: result)
    monkeypatch.setattr(server, "strike_required", lambda _shot: False)
    monkeypatch.setattr(server, "_emit_iwr6843_trigger_status", lambda *_args, **_kw: None)
    server._process_iwr6843_angle(shot)
    shot_models._attach_collision_model(shot)
    return shot, club, seen


@pytest.mark.parametrize("correction", [-0.002, 0.0, 0.00125])
def test_actual_runtime_server_publication_discloses_applied_shift(kiosk, monkeypatch, correction):
    shot, club, seen = _publish(kiosk, monkeypatch, correction)
    assert seen["impact"] == pytest.approx(0.05 + correction)
    alignment = club.to_dict()["club_anchor_alignment"]
    assert alignment == {"status": "applied", "shift_s": correction}
    assert shot.scene_heights["iwr_fit"]["club_anchor_alignment"] == alignment
    metrics = shot_metrics.from_record(shot.to_dict())
    assert len(metrics) == 37
    for name in ("club_path", "attack_angle", "face_angle", "spin_loft"):
        assert f"{correction * 1000:g} ms" in metrics[name]["note"]
        assert "model-anchor" in metrics[name]["note"]
    for name in ("ball_speed", "club_speed", "launch_vertical", "launch_horizontal", "spin_rate"):
        assert "model-anchor" not in (metrics[name].get("note") or "")


def test_default_matches_retained_runtime_snapshot_and_old_metric_fields(kiosk, monkeypatch):
    shot, club, _seen = _publish(kiosk, monkeypatch)
    saved = kiosk.iwr.replay_config_snapshot()
    assert club.club_anchor_alignment["shift_s"] == saved["club_impact_correction_s"] == -0.002
    record = shot.to_dict()
    new = shot_metrics.from_record(record)
    # Historical records lack the applied setting. Their numeric publication is identical.
    legacy = deepcopy(record)
    del legacy["scene_heights"]["iwr_fit"]["club_anchor_alignment"]
    old = shot_metrics.from_record(legacy)
    for name in new:
        assert {key: value for key, value in new[name].items() if key != "note"} == {
            key: value for key, value in old[name].items() if key != "note"
        }
    for name in ("club_path", "attack_angle", "face_angle", "spin_loft"):
        assert "shift unknown" in old[name]["note"]
        assert "-2 ms" not in old[name]["note"]
    assert record["scene_heights"]["iwr_fit"]["club_anchor_alignment"] == club.club_anchor_alignment


def test_missing_model_anchor_is_not_described_as_applied(kiosk, monkeypatch):
    shot, club, seen = _publish(kiosk, monkeypatch, impact=None)
    assert seen["impact"] is None
    assert club.club_anchor_alignment == {
        "status": "not_applied",
        "reason": "model impact anchor unavailable",
    }
    for name in ("club_path", "attack_angle"):
        note = shot_metrics.from_record(shot.to_dict())[name]["note"]
        assert "shift not applied" in note
        assert "-2 ms" not in note


@pytest.mark.parametrize("route", ["camera", "canonical", "candidate"])
def test_selected_route_controls_disclosure_not_retained_equal_numbers(kiosk, monkeypatch, route):
    shot, _club, _seen = _publish(kiosk, monkeypatch)
    if route == "camera":
        shot.experimental_fused_club_path_deg = shot.experimental_club_path_deg
        shot.experimental_fused_attack_angle_deg = shot.experimental_attack_angle_deg
    elif route == "canonical":
        shot.club_path_deg = shot.experimental_club_path_deg
        shot.club_angle_deg = shot.experimental_attack_angle_deg
    else:
        shot.experimental_attack_angle_status = "candidate_available"
    shot_models._attach_collision_model(shot)
    metrics = shot_metrics.from_record(shot.to_dict())
    for name in ("club_path", "attack_angle", "face_angle", "spin_loft"):
        assert ("model-anchor" in (metrics[name].get("note") or "")) == (route == "candidate")
    assert "model-anchor" not in (metrics["spin_rate"].get("note") or "")


def test_camera_only_record_has_no_iwr_anchor_claim():
    shot = fusion_shot(club_path_deg=None, club_angle_deg=None)
    assert all(
        "model-anchor" not in (entry.get("note") or "")
        for entry in shot_metrics.from_record(shot.to_dict()).values()
    )
