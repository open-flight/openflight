"""A shot whose IWR fit ran on other heights than its own says so on the fit's outputs.

Since 17 Nov 2026 a shot's ball is solved before its own fit, which takes that shot's
heights, so a live shot's fit and its downstream geometry never differ (first test).
Sessions recorded before then ran the fit first, on the heights the shots before had put
in force; the rest of this file keeps that disclosure working for them by running the
two stages in the old order.
"""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_surface_height_wiring import (
    RADAR,
    _kiosk,
    _precise,
    _shot_seen,
)

from openflight import server, shot_metrics
from openflight.iwr6843.launch_range import ShotBallRange
from openflight.iwr6843.lcmf import LCMFResult
from openflight.iwr6843.runtime import IWR6843ShotResult

kiosk = _kiosk


def _fit(kiosk, monkeypatch, shot, seen=None):
    measurement = LCMFResult(
        status="accepted",
        angle_deg=15.0,
        horizontal_deg=2.0,
        horizontal_confidence=0.95,
        horizontal_status="hlcmf_v3_accepted",
        n_frames=6,
        n_snapshots=24,
        component_std_deg=0.1,
    )
    result = IWR6843ShotResult(
        capture=SimpleNamespace(valid=True, sequence=1, raw=None),
        measurement=measurement,
        club_path=SimpleNamespace(
            accepted=True,
            path_deg=2.0,
            candidate_attack_angle_deg=-4.5,
            attack_angle_status="accepted",
            status="accepted",
            confidence=0.9,
            n_frames=6,
        ),
        ball_range=ShotBallRange(
            range_m=shot.ball_range_m,
            uncertainty_m=0.002,
            source="iwr_post_impact",
            label="measured",
            reason=None,
        ),
    )

    def process_shot(**kwargs):
        if seen is not None:
            seen.update(kwargs)
        return result

    monkeypatch.setattr(kiosk.iwr, "process_shot", process_shot)
    monkeypatch.setattr(server, "strike_required", lambda _shot: False)
    monkeypatch.setattr(server, "_emit_iwr6843_trigger_status", lambda *_args, **_kwargs: None)
    server._process_iwr6843_angle(shot)
    assert shot.launch_angle_vertical == 15.0
    assert shot.launch_angle_horizontal == 2.0


def test_in_the_live_order_the_fit_takes_the_shot_s_own_heights_and_nothing_changes_after(
    kiosk, monkeypatch
):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.04)
    seen = {}
    server._solve_surface_height(shot, archive)
    _fit(kiosk, monkeypatch, shot, seen)
    assert seen["calibration"].radar_height_m == pytest.approx(RADAR - 0.04, abs=0.001)
    assert seen["calibration"].reflecting_plane_depth_m == pytest.approx(0.04, abs=0.001)
    # the session's own calibration is not what a shot's solve rewrites
    assert kiosk.iwr.calibration.radar_height_m == pytest.approx(RADAR)
    fit = shot.scene_heights["iwr_fit"]["geometry"]
    assert fit["radar_height_m"] == pytest.approx(RADAR - 0.04, abs=0.001)
    age = shot.scene_heights["iwr_model_age"]
    assert age["status"] == "unchanged"
    assert age["fit_geometry"] == age["downstream_geometry"]
    metrics = shot_metrics.from_record(shot.to_dict())
    for name in ("launch_vertical", "launch_horizontal"):
        assert "surface update" not in (metrics[name]["note"] or "")


def test_a_shot_without_a_solve_runs_its_fit_on_the_unit_s_ground_and_says_nothing_changed(
    kiosk, monkeypatch
):
    monkeypatch.setattr(server, "camera_calibration_set", None)
    shot, archive = _shot_seen(0.04)
    seen = {}
    server._solve_surface_height(shot, archive)
    _fit(kiosk, monkeypatch, shot, seen)
    assert seen["calibration"].radar_height_m == pytest.approx(RADAR)
    assert shot.scene_heights["in_force"]["height_assumed"] is True
    assert shot.scene_heights["iwr_model_age"]["status"] == "not_applied"


def test_real_iwr_then_surface_stages_preserve_fit_and_disclose_changed_geometry(
    kiosk, monkeypatch
):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    before = deepcopy(shot.scene_heights["iwr_fit"])
    nominal = (shot.launch_angle_vertical, shot.launch_angle_horizontal, shot.ball_range_m)
    server._solve_surface_height(shot, archive)
    age = shot.scene_heights["iwr_model_age"]
    assert age["status"] == "changed"
    assert age["fit_geometry"]["radar_height_m"] == RADAR
    assert age["downstream_geometry"]["radar_height_m"] == pytest.approx(RADAR - 0.04)
    assert shot.scene_heights["iwr_fit"] == before
    assert (shot.launch_angle_vertical, shot.launch_angle_horizontal, shot.ball_range_m) == nominal
    record = shot.to_dict()
    baseline = deepcopy(record)
    baseline["scene_heights"]["iwr_model_age"]["status"] = "unchanged"
    old = shot_metrics.from_record(baseline)
    new = shot_metrics.from_record(record)
    for name in ("launch_vertical", "launch_horizontal"):
        assert "surface update" in new[name]["note"]
    for name in new:
        assert {k: v for k, v in new[name].items() if k != "note"} == {
            k: v for k, v in old[name].items() if k != "note"
        }
    for name in ("ball_speed", "club_speed", "ball_range", "spin_rate"):
        assert "surface update" not in (new[name]["note"] or "")
    kiosk.iwr.calibration.meta["radar_height_m"] = 9.0
    assert shot.scene_heights["iwr_fit"] == before


@pytest.mark.parametrize("case", ["unchanged", "rejected", "missing", "no_fit", "no_rig"])
def test_no_changed_fit_claim_without_successful_known_geometry(kiosk, monkeypatch, case):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.04)
    if case != "no_fit":
        _fit(kiosk, monkeypatch, shot)
    if case == "unchanged":
        solve = server._shot_surface_solve(shot, archive)
        server.surface_height_contributions.append(solve)
        server._apply_surface_heights(server.rig_geometry.enclosure_setup(), shot_number=0)
        _fit(kiosk, monkeypatch, shot)
    elif case == "rejected":
        shot.ball_range_label = "iwr_partial"
    elif case == "missing":
        shot.scene_heights["iwr_fit"]["geometry"]["radar_height_m"] = None
    elif case == "no_rig":
        monkeypatch.setattr(server, "rig_geometry", None)
    before = deepcopy((shot.scene_heights or {}).get("iwr_fit"))
    server._solve_surface_height(shot, archive)
    age = shot.scene_heights["iwr_model_age"]
    assert (
        age["status"]
        == {
            "unchanged": "unchanged",
            "rejected": "not_applied",
            "missing": "unknown",
            "no_fit": "unknown",
            "no_rig": "not_applied",
        }[case]
    )
    assert shot.scene_heights.get("iwr_fit") == before
    assert "surface update" not in (
        shot_metrics.from_record(shot.to_dict())["launch_vertical"]["note"] or ""
    )


def test_selected_producer_not_equal_number_controls_launch_warning(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    server._solve_surface_height(shot, archive)
    # K-LD7 publishes the same public source and value; ownership is still different.
    server._set_launch_producer(shot, "vertical", "kld7")
    server._put_launch_horizontal(
        shot, 2.0, 0.95, "radar", status=None, frame="target_line", producer="kld7"
    )
    for name in ("launch_vertical", "launch_horizontal"):
        assert "surface update" not in (
            shot_metrics.from_record(shot.to_dict())[name]["note"] or ""
        )
    server._set_launch_producer(shot, "vertical", "iwr6843")
    shot.launch_angle_vertical_source = "camera_fallback"
    assert "surface update" not in (
        shot_metrics.from_record(shot.to_dict())["launch_vertical"]["note"] or ""
    )
    server._put_launch_horizontal(
        shot, 2.0, 0.95, "camera_only_experimental", status=None, frame="target_line"
    )
    assert shot.input_sources["launch_producers"].get("horizontal") is None


def test_declined_horizontal_candidate_keeps_selected_iwr_ownership(kiosk, monkeypatch):
    shot, _archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    server._put_launch_horizontal(
        shot, 120.0, 0.95, "camera_only_experimental", status=None, frame="target_line"
    )
    assert shot.input_sources["launch_producers"]["horizontal"] == "iwr6843"


def test_camera_returning_selected_radar_keeps_ownership(kiosk, monkeypatch):
    shot, _archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    server._apply_camera_horizontal_decision(shot, 2.0, 0.95, "radar", producer="iwr6843")
    assert shot.input_sources["launch_producers"]["horizontal"] == "iwr6843"
    assert shot.scene_heights["iwr_fit"]["outputs"].count("launch_horizontal") == 1


@pytest.mark.parametrize("source", ["iwr", "iwr_candidate", "canonical", "camera_fused_chained"])
def test_club_notes_only_for_selected_iwr_sources(kiosk, monkeypatch, source):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    server._solve_surface_height(shot, archive)
    record = shot.to_dict()
    record["collision_model"] = {
        "inputs": {
            "club_path": {"value": 2.0, "source": source, "label": "measured"},
            "attack_angle": {"value": -4.5, "source": source, "label": "measured"},
        }
    }
    metrics = shot_metrics.from_record(record)
    baseline = deepcopy(record)
    baseline["scene_heights"]["iwr_model_age"]["status"] = "unchanged"
    before = shot_metrics.from_record(baseline)
    for name in ("club_path", "attack_angle"):
        assert ("surface update" in (metrics[name]["note"] or "")) == source.startswith("iwr")
        assert {key: value for key, value in metrics[name].items() if key != "note"} == {
            key: value for key, value in before[name].items() if key != "note"
        }


def test_independent_or_unowned_downstream_outputs_are_not_newly_annotated(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    server._solve_surface_height(shot, archive)
    record = shot.to_dict()
    record.update(
        {
            "spin_axis_deg": 3.0,
            "spin_axis_source": "measured radar",
            "spin_rpm": 5000.0,
            "spin_source": "measured",
            "carry_spin_adjusted": 120.0,
            "carry_status": "estimated",
            "collision_model": {
                "metrics": {
                    "face_angle": {
                        "value": 1.0,
                        "status": "calculated",
                        "source": "old collision",
                        "note": "saved note",
                    }
                }
            },
            "flight": {
                "as_measured": {
                    "metrics": {
                        "total": {
                            "value": 130.0,
                            "status": "calculated",
                            "source": "old flight",
                        }
                    }
                }
            },
        }
    )
    for name in ("spin_axis", "spin_rate", "face_angle", "carry", "total"):
        metric = shot_metrics.from_record(record)[name]
        assert metric["value"] is not None, name
        assert "surface update" not in (metric["note"] or "")


def test_source_and_lens_changes_alone_are_not_iwr_geometry_changes(kiosk, monkeypatch):
    shot, _archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    server.camera_capture_config["mount_height_m"] += 0.02
    server.setup_handoff_config["scene"]["lens_height_used_source"] = "different_source"
    assert server._iwr_model_age(shot, applied=True)["status"] == "unchanged"


def test_nonfinite_fit_geometry_is_unknown(kiosk, monkeypatch):
    shot, _archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    shot.scene_heights["iwr_fit"]["geometry"]["reflecting_plane_depth_m"] = float("nan")
    assert server._iwr_model_age(shot, applied=True)["status"] == "unknown"


@pytest.mark.parametrize("failed", [False, True])
def test_no_fit_record_without_returned_fit_evidence(kiosk, monkeypatch, failed):
    shot, _archive = _shot_seen(0.04)

    def process(**_kwargs):
        if failed:
            raise ValueError("synthetic process failure")
        return IWR6843ShotResult(capture=None, measurement=None)

    monkeypatch.setattr(kiosk.iwr, "process_shot", process)
    monkeypatch.setattr(server, "strike_required", lambda _shot: False)
    monkeypatch.setattr(server, "_emit_iwr6843_trigger_status", lambda *_args, **_kwargs: None)
    server._process_iwr6843_angle(shot)
    assert "iwr_fit" not in (shot.scene_heights or {})


def test_actual_kld7_stage_replaces_equal_number_iwr_ownership(kiosk, monkeypatch):
    from openflight.kld7.tracker import KLD7Angle

    shot, _archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    tracker = SimpleNamespace(
        snapshot_buffer=lambda: [],
        get_angle_for_shot=lambda **_kwargs: KLD7Angle(
            vertical_deg=15.0, horizontal_deg=2.0, confidence=0.95, num_frames=6
        ),
        get_club_angle=lambda **_kwargs: None,
        reset=lambda: None,
    )
    monkeypatch.setattr(server, "kld7_vertical", tracker)
    monkeypatch.setattr(server, "kld7_horizontal", tracker)
    monkeypatch.setattr(server, "iwr6843_runtime", None)
    monkeypatch.setattr(server, "camera_capture_runtime", None)
    for name in (
        "_shot_ball_context",
        "_snapshot_inclinometer_for_shot",
        "_record_ball_reference_check",
        "_attach_camera_replay",
        "_solve_surface_height",
        "_fuse_camera_measurements",
    ):
        monkeypatch.setattr(server, name, lambda *_args: None)
    server._enrich_shot_from_optional_hardware(shot)
    assert shot.input_sources["launch_producers"] == {"vertical": "kld7", "horizontal": "kld7"}
    assert shot.launch_angle_vertical == 15.0
    assert shot.launch_angle_horizontal == pytest.approx(server._reported_horizontal_deg(2.0))


def test_actual_camera_selector_restores_stored_iwr_after_another_producer(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    server._solve_surface_height(shot, archive)
    server._put_launch_horizontal(
        shot, 4.0, 0.95, "radar", status=None, frame="target_line", producer="kld7"
    )
    server._fuse_camera_ball_flight(shot, None)
    assert shot.launch_angle_horizontal == 2.0
    assert shot.input_sources["launch_producers"]["horizontal"] == "iwr6843"
    assert "surface update" in shot_metrics.from_record(shot.to_dict())["launch_horizontal"]["note"]


def test_actual_camera_vertical_selection_clears_iwr_ownership(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.04)
    _fit(kiosk, monkeypatch, shot)
    server._solve_surface_height(shot, archive)
    shot.camera_lens_intrinsics = "calibrated"
    server._apply_camera_fallback_launch(
        shot,
        {
            "status": "accepted",
            "vertical_deg": 5.0,
            "vertical_sd_deg": 0.2,
            "horizontal_deg": 1.0,
            "horizontal_sd_deg": 0.2,
        },
    )
    assert shot.launch_angle_vertical_source == "camera_fallback"
    assert shot.input_sources["launch_producers"]["vertical"] == "camera"
    assert "surface update" not in (
        shot_metrics.from_record(shot.to_dict())["launch_vertical"]["note"] or ""
    )


# --- a shot that could not locate its own ball says its height is assumed (17 Nov) --------


def test_a_shot_that_assumed_its_height_says_so_on_what_the_iwr_fitted(kiosk, monkeypatch):
    monkeypatch.setattr(server, "camera_calibration_set", None)
    shot, archive = _shot_seen(0.04)
    server._solve_surface_height(shot, archive)
    _fit(kiosk, monkeypatch, shot)
    assert shot.scene_heights["in_force"]["height_assumed"] is True

    metrics = shot_metrics.from_record(shot.to_dict())

    for name in ("launch_vertical", "launch_horizontal"):
        assert "ball height assumed" in metrics[name]["note"]
    for name in ("ball_speed", "club_speed", "spin_rate"):
        assert "ball height assumed" not in (metrics[name]["note"] or "")


def test_a_shot_that_located_its_own_ball_carries_no_assumed_note(kiosk, monkeypatch):
    _precise(monkeypatch)
    shot, archive = _shot_seen(0.04)
    server._solve_surface_height(shot, archive)
    _fit(kiosk, monkeypatch, shot)

    metrics = shot_metrics.from_record(shot.to_dict())

    for name in metrics:
        assert "ball height assumed" not in (metrics[name]["note"] or "")


@pytest.mark.parametrize("source", ["iwr", "iwr_candidate", "canonical", "camera_fused_chained"])
def test_the_assumed_note_reaches_the_club_numbers_only_when_the_iwr_fitted_them(
    kiosk, monkeypatch, source
):
    monkeypatch.setattr(server, "camera_calibration_set", None)
    shot, archive = _shot_seen(0.04)
    server._solve_surface_height(shot, archive)
    _fit(kiosk, monkeypatch, shot)
    record = shot.to_dict()
    record["collision_model"] = {
        "inputs": {
            "club_path": {"value": 2.0, "source": source, "label": "measured"},
            "attack_angle": {"value": -4.5, "source": source, "label": "measured"},
        }
    }

    metrics = shot_metrics.from_record(record)

    for name in ("club_path", "attack_angle"):
        assert ("ball height assumed" in (metrics[name]["note"] or "")) == source.startswith("iwr")
