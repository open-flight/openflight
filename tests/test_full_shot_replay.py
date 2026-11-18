"""Synthetic known-answer signals through the normal saved-shot analysis action."""

import json
from dataclasses import asdict

import numpy as np
import pytest

from openflight import full_shot_replay, rig_geometry, server, shot_metrics
from openflight.camera.impact_live import LiveAnalyser
from scripts.analysis import analyze_tester_session as runner, replay_raw_fusion
from tests import session_fixtures as signals


def prepared_signals(tmp_path):
    root = signals.capture_tree(tmp_path / "signals", shots=(1,), tester_setup=True)
    session = next((root / signals.TESTER).rglob("session_*.jsonl"))
    events = [json.loads(line) for line in session.read_text().splitlines()]
    events[0]["config"].pop("rig_geometry")
    for event in events:
        if event["type"] == "shot_detected":
            event.update(timestamp="2026-09-25T01:50:37+00:00", handed="RH")
        if event["type"] == "rolling_buffer_capture":
            event.update(
                trigger_timestamp=1790301037.0,
                first_byte_timestamp=1790301037.01,
                trigger_type="sound",
                capture_id="synthetic-own-ops-1",
            )
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    return root, session


def test_normal_action_recomputes_full_records_and_keeps_saved_metrics_separate(tmp_path):
    root, _ = prepared_signals(tmp_path)
    assert runner.analyze(root, signals.TESTER, package=True, viewer=None) == 0
    analysis = root / signals.TESTER / "analysis"
    report = json.loads(next((analysis / "replay").rglob("shot-001.json")).read_text())
    fresh = report["stages"]["full_shot"]
    metrics = fresh["metrics"]
    assert len(metrics) == 37
    assert all(record["status"] in shot_metrics.LABELS for record in metrics.values())
    assert metrics["ball_speed"]["value"] == pytest.approx(100.7, abs=0.3)
    assert metrics["launch_vertical"]["value"] == pytest.approx(18, abs=1)
    assert metrics["launch_horizontal"]["value"] == pytest.approx(
        signals.FLIGHT_HORIZONTAL_DEG, abs=0.2
    )
    assert fresh["status"] == "replayed" and fresh["errors"] == {}
    assert fresh["camera_fusion_context"]["camera_pose"]["status"] == "uncalibrated"
    assert fresh["session_uuid"] == signals.SESSION_UUID
    assert fresh["shot_number"] == 1 and fresh["source_published"] is True
    assert metrics["carry"]["value"] is None and metrics["carry"]["reason"]
    assert fresh["impact"]["status"] == "rejected"
    assert fresh["impact"]["reason_code"] == "no_ball_range_for_this_shot"
    review = json.loads((analysis / "session_review.json").read_text())
    attempt = next(row for row in review["attempts"] if row["shot_number"] == 1)
    reviewed = {row["key"]: row for row in attempt["replayed_kiosk_metrics"]}
    assert len(reviewed) == 37
    for key, record in metrics.items():
        assert reviewed[key]["value"] == record["value"]
        assert reviewed[key]["status"] == record["status"]
        assert reviewed[key]["reason"] == record["reason"]
    assert attempt["replayed_impact"] == fresh["impact"]
    assert "replayed.ball_speed" in (analysis / "attempts.csv").read_text()
    markdown = (analysis / "report.md").read_text()
    assert "Freshly recomputed metric records:" in markdown
    job = json.loads((analysis / "job.json").read_text())
    reproduced = runner.verify(root / job["bundle"]["path"], tmp_path)
    assert reproduced["status"] == "reproduced", reproduced["mismatches"]


def test_explicit_camera_disable_is_respected_by_full_chain(tmp_path):
    root, session = prepared_signals(tmp_path)
    args = runner._replay_args(session, 1, root)
    args.camera = False
    report = replay_raw_fusion.replay(args)
    fresh = report["stages"]["full_shot"]
    assert fresh["metrics"]["ball_speed"]["value"] > 100
    assert fresh["errors"]["camera"] == "camera replay not requested"
    assert fresh["impact"]["status"] == "rejected"


def test_raw_benchmark_call_does_not_implicitly_run_full_pipeline(tmp_path):
    root, session = prepared_signals(tmp_path)
    args = runner._replay_args(session, 1, root)
    args.full_shot = False
    assert "full_shot" not in replay_raw_fusion.replay(args)["stages"]


def _with_rig(session):
    """The session with the v3 rig file's snapshot, as a unit with a rig records it."""
    events = [json.loads(line) for line in session.read_text().splitlines()]
    rig = rig_geometry.RigGeometry.from_json("config/enclosure_v3_rig_geometry.json")
    parameters = asdict(rig)
    events[0]["config"]["rig_geometry"] = {
        "snapshot": {
            "parameters": parameters,
            "sha256": rig_geometry.geometry_fingerprint(parameters),
        }
    }
    for event in events:
        if event["type"] == "shot_detected":
            event["scene_heights"] = {"status": "historical_sentinel"}
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    return rig


def test_the_replay_places_the_shot_s_ball_before_its_iwr_fit_as_live_does(tmp_path, monkeypatch):
    """Live solves the shot's own ball (heights, ball point, side offset) and then runs the IWR
    fit with them. The replay ran the fit first, so a replayed fit had the session's heights
    and the setup's side offset, and its height solve could take a range live never has
    (fusion input audit, 17 Nov 2026, E1)."""
    root, session = prepared_signals(tmp_path)
    _with_rig(session)
    order, at_fit = [], {}
    run_stage = server._isolated_stage

    def recorded(shot, name, stage, *args, **kwargs):
        order.append(name)
        return run_stage(shot, name, stage, *args, **kwargs)

    def fit(shot):
        at_fit["heights"] = server._shot_heights(shot)
        at_fit["range_m"] = getattr(shot, "ball_range_m", None)

    monkeypatch.setattr(server, "_isolated_stage", recorded)
    monkeypatch.setattr(server, "_process_iwr6843_angle", fit)

    replay_raw_fusion.replay(runner._replay_args(session, 1, root))

    assert order.index("surface_height") < order.index("iwr6843")
    assert order.index("ball_reference") < order.index("surface_height")
    # the fit sees this shot's own heights record, as it does live
    assert at_fit["heights"] is not None
    assert at_fit["heights"]["source"] in ("solved_per_shot", "assumed_unit_ground")


def test_live_and_replay_run_the_ball_and_radar_stages_through_one_function(tmp_path, monkeypatch):
    root, session = prepared_signals(tmp_path)
    _with_rig(session)
    calls = []
    shared = server._ball_then_radar_stages

    def recorded(shot, archive):
        calls.append(shot)
        return shared(shot, archive)

    monkeypatch.setattr(server, "_ball_then_radar_stages", recorded)
    monkeypatch.setattr(server, "_process_iwr6843_angle", lambda _shot: None)

    replay_raw_fusion.replay(runner._replay_args(session, 1, root))

    assert len(calls) == 1


def test_full_replay_exports_fresh_surface_refusal_and_heights_used(tmp_path, monkeypatch):
    root, session = prepared_signals(tmp_path)
    rig = _with_rig(session)
    monkeypatch.setattr(server, "_lis3dh_camera_pitch", lambda _pose: 0.0)
    monkeypatch.setattr(
        server,
        "_shot_resting_ball",
        lambda _archive: {
            "x_px": 160.0,
            "y_px": 110.0,
            "diameter_px": 6.0,
        },
    )

    def own_range(shot):
        shot.ball_range_m = 1.8
        shot.ball_range_uncertainty_m = 0.01
        shot.ball_range_source = "iwr_post_impact"
        shot.ball_range_label = "measured"

    monkeypatch.setattr(server, "_process_iwr6843_angle", own_range)
    fresh = replay_raw_fusion.replay(runner._replay_args(session, 1, root))["stages"]["full_shot"]
    heights = fresh["scene_heights"]
    assert heights["status"] == "run"
    assert heights["shot_solve"]["reason_code"] == "uncalibrated_camera_geometry"
    # this shot could not solve its own ball: it assumes the unit's ground and says so
    assert heights["in_force"]["source"] == "assumed_unit_ground"
    assert heights["in_force"]["height_assumed"] is True
    assert heights["in_force"]["lens_height_m"] == pytest.approx(
        rig.enclosure_setup().camera_mount_height_m
    )
    assert heights["iwr_lcmf_used"]["lens_height_m"] is not None


def test_impact_and_final_metrics_use_production_publication_serialization(tmp_path, monkeypatch):
    root, session = prepared_signals(tmp_path)
    events = [json.loads(line) for line in session.read_text().splitlines()]
    entry = next(event for event in events if event["type"] == "rolling_buffer_capture")
    times = np.arange(4096) / 30000
    speed = np.where(times < 0.068, 75.0, 100.7) / 2.23694
    phase = 2 * np.pi * np.cumsum(2 * speed / 0.01243) / 30000
    entry.update(
        sample_time=0.0,
        trigger_time=0.068,
        i_samples=(2048 + 500 * np.cos(phase)).astype(int).tolist(),
        q_samples=(2048 + 500 * np.sin(phase)).astype(int).tolist(),
    )
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    shots, jobs = [], []
    produce_ops = full_shot_replay._fresh_ops

    def retain_fresh_shot(*args):
        shot = produce_ops(*args)
        shots.append(shot)
        return shot

    def analyse(_self, job):
        expected = server.shot_to_dict(shots[-1])
        assert job["shot"] == expected
        assert job["shot"]["ball_speed_mph"] == 100.7
        jobs.append(job)
        return {"status": "rejected", "reason": "known-answer impact job boundary"}

    monkeypatch.setattr(full_shot_replay, "_fresh_ops", retain_fresh_shot)
    monkeypatch.setattr(LiveAnalyser, "analyse", analyse)
    fresh = replay_raw_fusion.replay(runner._replay_args(session, 1, root))["stages"]["full_shot"]
    assert jobs and "impact" not in fresh["errors"]
    assert fresh["metrics"] == server.shot_to_dict(shots[-1])["metrics"]
    assert fresh["metrics"]["club_speed"]["value"] > 0
    assert fresh["metrics"]["smash_factor"]["value"] > 1
    assert fresh["metrics"]["smash_factor"]["source"] == shot_metrics.SMASH_RADIAL_SOURCE
