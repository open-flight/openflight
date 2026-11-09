"""One matched calibration set serves full-resolution setup and binned shots."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from openflight.camera import tester_server as ts
from tests.test_free_play import Jobs
from tests.test_tester_server import eligible_app, reviewed_package, setup_saw_ball
from tests.test_tester_tee_range_flow import EligibleSetup, FakeLive, FakeTilt

RIG = Path("config/enclosure_v3_rig_geometry.json")
CALIBRATIONS = Path("config/camera-calibration/6mm")
TILT = {"pitch_deg": 0.0, "roll_deg": 0.0, "camera_pitch_deg": 0.0}


def test_real_box_setup_route_selects_full_resolution_pair(tmp_path, monkeypatch):
    class Tilt(FakeTilt):
        def reading(self):
            return {"status": "stable", **TILT}

    seen = []
    original = ts._reference_ball_camera

    def camera(*args, **kwargs):
        result = original(*args, **kwargs)
        seen.append((args[0].arm_id, result.source))
        return result

    monkeypatch.setattr(ts, "_reference_ball_camera", camera)
    app = ts.create_app(
        sessions_root=tmp_path / "sessions",
        rig_geometry=RIG,
        live_view=FakeLive(),
        tilt=Tilt(),
        manager=Jobs(),
        setup_policy=EligibleSetup(),
        camera_calibration_dir=CALIBRATIONS,
        lens_settings_path=tmp_path / "lens.json",
        camera_tilt_path=tmp_path / "tilt.json",
        lis3dh_mount_path=tmp_path / "mount.json",
    )
    response = app.test_client().get("/api/tester/placement-box?tester_id=tester")
    assert response.status_code == 200
    assert response.get_json().get("projection"), response.get_json()
    assert ("arm5", "calibrated_candidate_unqualified") in seen


def test_directory_only_lens_listing_uses_calibrated_intrinsics(tmp_path):
    app = ts.create_app(
        sessions_root=tmp_path / "sessions",
        rig_geometry=RIG,
        camera_calibration_dir=CALIBRATIONS,
        optical_calibration_dir=tmp_path / "absent",
        lens_settings_path=tmp_path / "lens.json",
    )
    body = app.test_client().get("/api/tester/lens").get_json()
    six_mm = next(lens for lens in body["lenses"] if lens["lens_id"] == "6mm")
    assert six_mm["intrinsics"] == "calibrated"


def test_normal_run_route_forwards_set_and_child_selects_binned_pair(tmp_path, monkeypatch):
    from openflight.camera.calibrated_projection import load_calibration_dir
    from openflight.rig_geometry import RigGeometry

    tester = "20260922-name"
    setup_saw_ball(tmp_path, arms=("arm6",))
    monkeypatch.setattr(ts, "setup_light_warning", lambda _: {"light_index_dn_per_us_gain": 0.25})
    jobs = Jobs()
    app = eligible_app(
        sessions_root=tmp_path,
        manager=jobs,
        rig_geometry=RIG,
        camera_calibration_dir=CALIBRATIONS,
        internal_sync_clock_package=reviewed_package(tmp_path),
    )
    response = app.test_client().post(
        "/api/tester/run",
        json={
            "action": "free_play",
            "tester_id": tester,
            "arm_id": "arm1",
            "environment": "indoors",
            "resolution": "arm6",
            "trigger_policy": "iwr_led",
        },
    )
    assert response.status_code == 202, response.get_json()
    command = jobs.calls[0][1][0]
    directory = command[command.index("--camera-calibration-dir") + 1]
    assert directory == str(CALIBRATIONS)
    assert "--camera-optical-calibration" not in command
    rig = RigGeometry.from_json(RIG)
    child_set = load_calibration_dir(
        directory, rig_params_sha256=rig.snapshot()["sha256"], iwr_offset_mm=rig.iwr_offset_mm
    )
    assert child_set.pair_for(640, 400).placement["accuracy_qualified"] is False


@pytest.mark.parametrize("arm_id", ["arm5", "arm6"])
def test_one_set_builds_real_setup_and_shot_cameras(arm_id):
    arm = ts.ARMS[arm_id]
    camera = ts._reference_ball_camera(arm, RIG, TILT, None, None, calibration_dir=CALIBRATIONS)
    assert camera.source == "calibrated_candidate_unqualified"
    assert camera.accuracy_qualified is False
    assert (camera.image_width_px, camera.image_height_px) == (arm.width, arm.height)
    assert camera.ray_model.snapshot["placement"]["camera_origin_lfu"][2] == 0.093
    assert (
        camera.ray_model.snapshot["artifact"]["mode_profile"]["saved_image"]["width"] == arm.width
    )
    optical, placement = ts._calibration_paths(arm, RIG, None, None, CALIBRATIONS)
    identity = ts._guided_camera_input_identity(
        arm,
        camera,
        rig_geometry=RIG,
        optical_calibration=optical,
        camera_placement=placement,
        orientation=TILT,
    )
    assert identity["camera_calibration_sha256"] == hashlib.sha256(optical.read_bytes()).hexdigest()
    assert identity["camera_placement_sha256"] == hashlib.sha256(placement.read_bytes()).hexdigest()
    assert identity["camera_model"]["accuracy_qualified"] is False


def test_selected_set_pair_is_refused_if_missing_or_changed(tmp_path):
    shutil.copytree(CALIBRATIONS, tmp_path / "set")
    directory = tmp_path / "set"
    placement = directory / "1280x800.placement.json"
    payload = json.loads(placement.read_text())
    payload["rig_geometry_sha256"] = "wrong-rig"
    placement.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="rig_geometry_sha256"):
        ts._reference_ball_camera(ts.ARMS["arm5"], RIG, TILT, None, None, calibration_dir=directory)
    placement.unlink()
    with pytest.raises(ValueError, match="missing"):
        ts._reference_ball_camera(ts.ARMS["arm5"], RIG, TILT, None, None, calibration_dir=directory)


def test_explicit_pair_keeps_precedence_and_cannot_rescue_wrong_mode():
    optical = CALIBRATIONS / "640x400.optical.json"
    placement = CALIBRATIONS / "640x400.placement.json"
    with pytest.raises(ValueError, match="mode"):
        ts._reference_ball_camera(
            ts.ARMS["arm5"], RIG, TILT, optical, placement, calibration_dir=CALIBRATIONS
        )
    camera = ts._reference_ball_camera(
        ts.ARMS["arm6"], RIG, TILT, optical, placement, calibration_dir=Path("absent")
    )
    assert camera.source == "calibrated_candidate_unqualified"


def test_free_play_child_receives_mode_set_without_fixed_pair(tmp_path):
    params = ts.TesterParameters("tester", "arm6", "indoors")
    commands, _ = ts.action_commands(
        "free_play",
        params,
        tmp_path,
        RIG,
        tester_setup={"config_hash": "hash", "inclinometer_bus": 1, "inclinometer_address": 0x18},
        camera_calibration_dir=CALIBRATIONS,
    )
    command = commands[0]
    assert command[command.index("--camera-calibration-dir") + 1] == str(CALIBRATIONS)
    assert "--camera-optical-calibration" not in command


def test_child_explicit_pair_keeps_precedence_over_set(tmp_path):
    optical = CALIBRATIONS / "640x400.optical.json"
    placement = CALIBRATIONS / "640x400.placement.json"
    commands, _ = ts.action_commands(
        "free_play",
        ts.TesterParameters("tester", "arm6", "indoors"),
        tmp_path,
        RIG,
        tester_setup={"config_hash": "hash", "inclinometer_bus": 1, "inclinometer_address": 0x18},
        optical_calibration=optical,
        camera_placement=placement,
        camera_calibration_dir=tmp_path / "absent",
    )
    assert "--camera-calibration-dir" not in commands[0]
    assert commands[0][commands[0].index("--camera-optical-calibration") + 1] == str(optical)
