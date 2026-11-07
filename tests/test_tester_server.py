"""Tests for the mode-study capture runner."""

from __future__ import annotations

import hashlib
import json
import math
import struct
import sys
import threading
import time
import zipfile
import zlib
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from openflight import session_bundle
from openflight.camera import session_review_routes as review_routes, tester_server as ts
from openflight.camera.reference_ball_range import (
    BallPlaneCamera,
    ReferenceBallRangeCandidate,
    ReferenceBallRangeResult,
)
from openflight.camera.static_exposure import SETTLE_LIMIT
from tests.session_fixtures import TESTER, capture_tree

RIG = ts.DEFAULT_RIG_GEOMETRY
TESTER_SETUP = {
    "config_hash": "test-config",
    "inclinometer_bus": 1,
    "inclinometer_address": 0x18,
    "inclinometer_zero_offset_deg": 0.0,
}


class _EligibleSetup:
    def _result(self, tester_id):
        return {
            "eligible": True,
            "config_hash": "test-config",
            "tester_id": tester_id,
            "operator_confirmation": {"confirmed": True, "confirmed_at": "test"},
            "checks": [],
            "blockers": [],
        }

    def evaluate(self, tester_id, _reading):
        return self._result(tester_id)

    def require(self, tester_id, _reading, _action, **_kwargs):
        return self._result(tester_id)

    def confirmation_valid(self, _tester_id):
        return True

    def current_config_hash(self):
        return "test-config"


def eligible_app(**kwargs):
    return ts.create_app(setup_policy=_EligibleSetup(), **kwargs)


def test_standalone_trigger_policy_configuration_reaches_controller(tmp_path):
    app = eligible_app(sessions_root=tmp_path / "sessions", internal_sync_trigger_policy="iwr_led")
    controller = app.extensions["openflight_internal_sync"]
    assert controller.trigger_policy_name == "iwr_led"
    assert (
        app.test_client()
        .get("/api/tester/internal-sync")
        .json["configured_trigger_policy"]["policy"]
        == "iwr_led"
    )


# Free play runs only a chosen trigger architecture, which needs the reviewed IWR package.
FREE_PLAY_ROUTE = {"trigger_policy": "ops_led"}


def reviewed_package(root):
    package = root / "sealed-clock-package"
    package.mkdir(exist_ok=True)
    (package / "MANIFEST.json").write_text("{}")
    return package


@pytest.mark.parametrize("normal_configured", [False, True])
def test_inspection_package_is_explicit_and_separate_from_native_capture(
    tmp_path, normal_configured
):
    normal = reviewed_package(tmp_path) if normal_configured else None
    diagnostic = tmp_path / "diagnostic-package"
    app = eligible_app(
        sessions_root=tmp_path / "sessions",
        internal_sync_clock_package=normal,
        internal_sync_diagnostic_package=diagnostic,
        internal_sync_stationary_ball_box=(10, 20, 90, 120),
    )
    controller = app.extensions["openflight_internal_sync"]
    assert controller.package == normal
    assert controller.inspection_package == diagnostic.resolve()
    assert controller.stationary_ball_box == (10, 20, 90, 120)
    state = app.test_client().get("/api/tester/internal-sync").json
    assert state["configured"] is normal_configured and state["inspection_configured"] is True
    native = app.test_client().get("/api/tester/free-play/native-sync").json
    assert native["configured"] is normal_configured


SETUP_BALL_PX = {"x_px": 612.0, "y_px": 505.0, "diameter_px": 34.0}


def setup_saw_ball(root, tester="20260922-name", arms=("arm5",), status="selected"):
    """A finished setup whose camera found the ball (radar unresolved), as the current epoch."""
    from openflight import tee_range, tee_range_setup  # pylint: disable=import-outside-toplevel

    candidates = [
        tee_range.TeeRangeCandidate(
            candidate_id=f"camera-setup-1-{arm}",
            source="camera_reference_ball_size_range",
            source_group="camera",
            radar_slant_range_m=None,
            uncertainty_m=None,
            selectable=False,
            evidence={
                "result": {
                    "status": status,
                    "selected": SETUP_BALL_PX if status == "selected" else None,
                }
            },
        )
        for arm in arms
    ]
    solution = tee_range.TeeRangeSolution.unresolved(
        candidates, reason="qualification_artifact_missing"
    )
    epoch = tee_range_setup.TeeRangeEvidenceEpoch(
        epoch_id="setup-1", created_at_utc="2026-09-29T18:00:00Z", solution=solution
    )
    tee_range_setup.write_epoch(root / tester, epoch, make_current=True)


def params(**overrides):
    payload = {
        "tester_id": "20260922-name",
        "arm_id": "arm1",
        "environment": "indoors",
    }
    payload.update(overrides)
    return ts.TesterParameters.from_payload(payload)


def screened(root, p, gain=6.0):
    """An arm whose gain step ran at its own exposure."""
    ts.write_arm_state(root, p, gain=gain, gain_exposure_us=p.arm.exposure_us)


class TestTheArmsAreThePlan:
    def test_the_five_arms_exist_in_order(self):
        assert ts.ARM_ORDER == ("arm1", "arm2", "arm3", "arm4", "arm5", "arm6")
        shape = {a: (x.width, x.fps, x.exposure_us) for a, x in ts.ARMS.items() if a != "arm6"}
        assert shape == {
            "arm1": (320, 450.0, 300),
            "arm2": (320, 450.0, 175),
            "arm3": (320, 450.0, 87),
            "arm4": (640, 120.0, 300),
            "arm5": (1280, 120.0, 300),
        }

    def test_the_ceiling_is_a_millimetre_budget_the_same_in_every_mode(self):
        # 4 mm of smear at the 7-iron's measured 13.6 m/s across the image
        assert ts.EXPOSURE_CEILING_US * 13.6 / 1000 == pytest.approx(4.0, abs=0.1)
        for arm_id in ("arm1", "arm4", "arm5"):
            assert ts.ARMS[arm_id].exposure_us == ts.EXPOSURE_CEILING_US

    def test_it_is_a_seven_iron_study_of_five_swings(self):
        assert ts.CLUB == "7-iron"
        assert ts.SWINGS_PER_ARM == 5


class TestParameters:
    def test_tester_id_rejects_path_traversal(self):
        with pytest.raises(ValueError, match="tester_id"):
            params(tester_id="../../etc")

    def test_unknown_arm_is_rejected(self):
        with pytest.raises(ValueError, match="unknown arm"):
            params(arm_id="arm9")

    def test_environment_is_one_tap(self):
        with pytest.raises(ValueError, match="indoors or outdoors"):
            params(environment="garage")

    def test_no_geometry_and_no_exposure_are_typed(self):
        p = params()
        assert not hasattr(p, "geometry")
        assert not hasattr(p, "exposure_us")


class TestGainChoice:
    def test_lowest_acceptable_gain_wins(self):
        results = [
            {"gain": 2.0, "mean": 40.0, "clipped_pct": 0.0},
            {"gain": 6.0, "mean": 95.0, "clipped_pct": 0.1},
            {"gain": 10.0, "mean": 140.0, "clipped_pct": 0.08},
        ]
        choice = ts.choose_gain(results)
        assert choice["gain"] == 6.0
        assert choice["lighting_required"] is False

    def test_clipping_disqualifies_even_when_the_mean_is_in_band(self):
        results = [
            {"gain": 4.0, "mean": 120.0, "clipped_pct": 3.0},
            {"gain": 8.0, "mean": 130.0, "clipped_pct": 0.05},
        ]
        assert ts.choose_gain(results)["gain"] == 8.0

    def test_nothing_acceptable_says_lighting_required_at_the_ceiling(self):
        results = [
            {"gain": 8.0, "mean": 30.0, "clipped_pct": 0.0},
            {"gain": 12.0, "mean": 40.0, "clipped_pct": 0.0},
            {"gain": 15.9, "mean": 60.0, "clipped_pct": 0.0},
        ]
        choice = ts.choose_gain(results)
        assert choice["lighting_required"] is True
        assert choice["gain"] == 12.0

    def test_a_gain_above_the_ceiling_is_never_picked_even_in_band(self):
        # above ~12x the floor lifts: brighter frames, no more signal
        results = [
            {"gain": 12.0, "mean": 70.0, "clipped_pct": 0.0},
            {"gain": 14.0, "mean": 90.0, "clipped_pct": 0.0},
        ]
        choice = ts.choose_gain(results)
        assert choice["gain"] == 12.0 and choice["lighting_required"] is True

    def test_sun_too_bright_at_every_gain_is_too_bright_not_lighting_required(self):
        # Outdoors 29 Sept: at 300 us even gain 2 left the hitting zone at median 144
        # with 20 % clipped, and the old rule saved gain 12 as "lighting required"
        results = [
            {
                "gain": 2.0,
                "mean": 184.2,
                "clipped_pct": 45.5,
                "zone_median": 144.0,
                "zone_clipped_pct": 20.6,
            },
            {
                "gain": 4.0,
                "mean": 228.5,
                "clipped_pct": 65.6,
                "zone_median": 255.0,
                "zone_clipped_pct": 59.8,
            },
            {
                "gain": 12.0,
                "mean": 254.6,
                "clipped_pct": 99.3,
                "zone_median": 255.0,
                "zone_clipped_pct": 98.7,
            },
        ]

        choice = ts.choose_gain(results)

        assert choice["too_bright"] is True
        assert choice["lighting_required"] is False
        assert choice["gain"] == 2.0
        # the light needs well under gain 2 at 300 us: shorter exposures carry it
        assert choice["gain_at_300_equivalent"] < 2.0

    def test_the_hitting_zone_decides_when_the_screen_recorded_it(self):
        # a clipped sky no longer disqualifies a hitting zone that is in band
        results = [
            {
                "gain": 1.0,
                "mean": 170.0,
                "clipped_pct": 40.0,
                "zone_median": 110.0,
                "zone_clipped_pct": 1.0,
            },
            {
                "gain": 2.0,
                "mean": 200.0,
                "clipped_pct": 55.0,
                "zone_median": 200.0,
                "zone_clipped_pct": 30.0,
            },
        ]

        choice = ts.choose_gain(results)

        assert choice["gain"] == 1.0
        assert choice["too_bright"] is False and choice["lighting_required"] is False
        assert choice["gain_at_300_equivalent"] == 1.0

    def test_the_gain_screen_starts_at_unity_gain(self):
        assert ts.GAIN_SCREEN.split(",")[0] == "1"

    def test_empty_screen_is_an_error(self):
        with pytest.raises(ValueError):
            ts.choose_gain([])

    def test_light_index_is_the_slope_above_the_floor_at_the_applied_exposure(self):
        # the first real screen: 87 us requested, 80 applied, floor 31.7; the
        # top gains lift the floor and must not bend the fit
        results = [
            {
                "exposure_us": 87,
                "metadata_exposure_us": 80,
                "gain": g,
                "metadata_gain": g,
                "mean": 31.66 + 0.57 * g,
            }
            for g in (2.0, 4.0, 6.0, 8.0, 10.0, 12.0)
        ] + [
            {"exposure_us": 87, "metadata_exposure_us": 80, "gain": 14.0, "mean": 44.9},
            {"exposure_us": 87, "metadata_exposure_us": 80, "gain": 15.9, "mean": 60.7},
        ]
        light = ts.light_index(results)
        assert light["light_index"] == pytest.approx(0.57 / 80)
        assert light["black_floor_dn"] == pytest.approx(31.66)

    def test_light_index_is_the_same_whatever_gain_is_picked(self):
        results = [
            {"exposure_us": 300, "gain": g, "mean": 16.0 + 2.1 * g} for g in (2.0, 6.0, 10.0)
        ]
        assert ts.light_index(results)["light_index"] == pytest.approx(2.1 / 300)

    def test_one_gain_cannot_separate_light_from_floor(self):
        assert ts.light_index([{"exposure_us": 300, "gain": 4.0, "mean": 50.0}]) == {
            "light_index": None,
            "black_floor_dn": None,
        }


class TestCommands:
    def test_unknown_action_is_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="unknown tester action"):
            ts.action_commands("rm -rf /", params(), tmp_path, RIG)

    def test_preflight_probes_the_iwr_cli_on_the_configured_stable_port(self, tmp_path):
        commands, _ = ts.action_commands(
            "preflight",
            params(),
            tmp_path,
            RIG,
            iwr_static_port="/dev/serial/by-id/iwr-if00-port0",
        )

        # Check the unit (19 Oct): one script reads the OPS243, the camera and the IWR
        probe = commands[0]
        assert ts.Path(probe[1]).name == "check_unit.py"
        flag = probe.index("--iwr-port")
        assert probe[flag : flag + 2] == ["--iwr-port", "/dev/serial/by-id/iwr-if00-port0"]

    def test_preflight_keeps_iwr_cli_autodetection_when_no_port_is_configured(self, tmp_path):
        commands, _ = ts.action_commands("preflight", params(), tmp_path, RIG)

        assert ts.Path(commands[0][1]).name == "check_unit.py"
        assert "--iwr-port" not in commands[0]

    @pytest.mark.parametrize(
        ("operator_reset", "expected"),
        [(True, ["--operator-reset", "pressed"]), (False, ["--operator-reset", "not-pressed"])],
    )
    def test_preflight_records_whether_the_operator_pressed_reset(
        self, tmp_path, operator_reset, expected
    ):
        commands, _ = ts.action_commands(
            "preflight", params(), tmp_path, RIG, operator_reset=operator_reset
        )

        assert commands[0][-2:] == expected

    def test_preflight_leaves_the_reset_record_unknown_when_not_reported(self, tmp_path):
        commands, _ = ts.action_commands("preflight", params(), tmp_path, RIG)

        assert "--operator-reset" not in commands[0]

    def test_gain_step_screens_gain_at_the_arms_exposure(self, tmp_path):
        commands, log_path = ts.action_commands("gain", params(arm_id="arm5"), tmp_path, RIG)
        command = commands[0]
        assert command[command.index("--exposures-us") + 1] == "300"
        assert command[command.index("--gains") + 1] == ts.GAIN_SCREEN
        assert "--no-prompt" in command
        assert log_path.name == "gain.log"

    def test_every_arm_screens_its_own_gain(self, tmp_path):
        commands, _ = ts.action_commands("gain", params(arm_id="arm3"), tmp_path, RIG)
        assert commands[0][commands[0].index("--exposures-us") + 1] == "87"

    def test_a_gain_screened_at_another_exposure_is_stale(self, tmp_path):
        p = params(tee_mm=1524)
        ts.write_arm_state(tmp_path, p, gain=15.9, gain_exposure_us=87)
        with pytest.raises(RuntimeError, match="gain step"):
            ts.action_commands("swings", p, tmp_path, RIG)

    def test_swings_refuse_to_run_before_the_gain_is_known(self, tmp_path):
        with pytest.raises(RuntimeError, match="gain step"):
            ts.action_commands("swings", params(), tmp_path, RIG)

    def test_swings_drive_the_kiosk_with_rig_geometry_and_inclinometer(self, tmp_path):
        p = params(arm_id="arm4", tee_mm=1524)
        screened(tmp_path, p)
        commands, _ = ts.action_commands("swings", p, tmp_path, RIG, tester_setup=TESTER_SETUP)
        command = commands[0]
        assert command[1].endswith("start-kiosk.sh")
        for flag in ("--debug", "--iwr6843", "--inclinometer", "--camera-capture"):
            assert flag in command
        assert command[command.index("--rig-geometry") + 1] == str(RIG)
        assert command[command.index("--camera-capture-exposure-us") + 1] == "300"
        assert command[command.index("--camera-capture-gain") + 1] == "6.0"
        assert command[command.index("--camera-capture-width") + 1] == "640"
        assert command[command.index("--session-location") + 1] == "arm4"
        # the fixes the first run would otherwise have tripped on
        assert "--camera-capture-manual-exposure" in command
        assert command[command.index("--radar-port") + 1] == "/dev/ttyAMA0"
        assert command[command.index("--club") + 1] == "7-iron"
        # the ball range reaches the kiosk in the setup record, never as a flag
        assert command[command.index("--setup-file") + 1].endswith(ts.SETUP_FILE)
        assert not [token for token in command if token.startswith("--iwr6843-tee")]
        assert command[command.index("--log-dir") + 1].endswith("run-01")

    @pytest.mark.parametrize("action", ["swings", "ladder"])
    def test_the_kiosk_uses_the_testers_iwr_calibration(self, tmp_path, action):
        # C10: a --iwr-calibration override used to stop at the setup
        p = params(arm_id="arm4", tee_mm=1524)
        screened(tmp_path, p)
        calibration = tmp_path / "board-7-calibration.json"

        chosen = ts.action_commands(
            action, p, tmp_path, RIG, tester_setup=TESTER_SETUP, iwr_calibration=calibration
        )[0][0]
        default = ts.action_commands(action, p, tmp_path, RIG, tester_setup=TESTER_SETUP)[0][0]

        assert chosen[chosen.index("--iwr6843-cal") + 1] == str(calibration)
        assert default[default.index("--iwr6843-cal") + 1] == str(ts.DEFAULT_IWR_CALIBRATION)

    @pytest.mark.parametrize("action", ["swings", "ladder"])
    def test_kiosk_runs_own_the_iwr_port_the_hardware_check_verified(self, tmp_path, action):
        p = params(arm_id="arm4", tee_mm=1524)
        screened(tmp_path, p)
        stable = "/dev/serial/by-id/iwr-if00-port0"

        pinned = ts.action_commands(
            action, p, tmp_path, RIG, tester_setup=TESTER_SETUP, iwr_static_port=stable
        )[0][0]
        detected = ts.action_commands(action, p, tmp_path, RIG, tester_setup=TESTER_SETUP)[0][0]

        assert pinned[pinned.index("--iwr6843-port") + 1] == stable
        assert "--iwr6843-port" not in detected

    def test_the_exposure_arms_share_arm_1s_mode(self, tmp_path):
        p = params(arm_id="arm2", tee_mm=1524)
        screened(tmp_path, p)
        command = ts.action_commands("swings", p, tmp_path, RIG, tester_setup=TESTER_SETUP)[0][0]
        assert command[command.index("--camera-capture-exposure-us") + 1] == "175"
        assert command[command.index("--camera-capture-width") + 1] == "320"
        assert command[command.index("--camera-capture-fps") + 1] == "450.0"

    def test_calibrated_fusion_files_reach_every_capture_kiosk(self, tmp_path):
        p = params(arm_id="arm4", tee_mm=1524)
        screened(tmp_path, p)
        optical = tmp_path / "optical.json"
        placement = tmp_path / "placement.json"
        command = ts.action_commands(
            "swings",
            p,
            tmp_path,
            RIG,
            tester_setup=TESTER_SETUP,
            optical_calibration=optical,
            camera_placement=placement,
        )[0][0]
        assert command[command.index("--camera-optical-calibration") + 1] == str(optical)
        assert command[command.index("--camera-placement") + 1] == str(placement)

    @pytest.mark.parametrize("missing", ["calibration", "placement"])
    def test_capture_refuses_a_partial_calibrated_fusion_configuration(self, tmp_path, missing):
        p = params(arm_id="arm4", tee_mm=1524)
        screened(tmp_path, p)
        options = {
            "optical_calibration": tmp_path / "optical.json",
            "camera_placement": tmp_path / "placement.json",
        }
        options["optical_calibration" if missing == "calibration" else "camera_placement"] = None
        with pytest.raises(ValueError, match="requires both calibration and placement"):
            ts.action_commands("swings", p, tmp_path, RIG, tester_setup=TESTER_SETUP, **options)


def _write_session(root, arm_id, statuses, dumps=None, run="run-01"):
    paired = root / arm_id / "paired" / run
    camera = paired / arm_id / "camera"
    camera.mkdir(parents=True)
    (paired / "iwr6843").mkdir()
    lines = []
    for index, status in enumerate(statuses, start=1):
        shot = camera / f"camera_1_{index:03d}"
        shot.mkdir()
        (shot / "frames.npz").write_bytes(b"frames")
        lines.append(
            json.dumps(
                {
                    "type": "shot_detected",
                    "shot_number": index,
                    "experimental_fused_club_path_status": status,
                }
            )
        )
    for index in range(dumps if dumps is not None else len(statuses)):
        (paired / "iwr6843" / f"iwr6843_1_{index:03d}.l3dump").write_bytes(b"dump")
    (paired / "session_20260922_000000_arm.jsonl").write_text("\n".join(lines) + "\n")


class TestProgressCountsAcceptedNotFiles:
    def test_accepted_is_the_estimators_verdict(self, tmp_path):
        root = ts.tester_root(tmp_path, "20260922-name")
        _write_session(
            root, "arm1", ["ok", "ok", "low_light", "ok", "rejected_insufficient_features"]
        )
        progress = ts.arm_progress(tmp_path, params())
        assert progress["attempted"] == 5
        assert progress["accepted"] == 3
        assert progress["complete"] is False
        assert progress["status_histogram"] == {
            "ok": 3,
            "low_light": 1,
            "rejected_insufficient_features": 1,
        }

    def test_five_accepted_completes_the_arm_however_many_were_hit(self, tmp_path):
        root = ts.tester_root(tmp_path, "20260922-name")
        _write_session(root, "arm1", ["ok"] * 5 + ["low_light"] * 3)
        progress = ts.arm_progress(tmp_path, params())
        assert progress["attempted"] == 8
        assert progress["accepted"] == 5
        assert progress["complete"] is True

    def test_a_partial_radar_dump_is_not_counted_as_a_dump(self, tmp_path):
        root = ts.tester_root(tmp_path, "20260922-name")
        _write_session(root, "arm1", ["ok", "ok"], dumps=2)
        paired = root / "arm1" / "paired" / "run-01" / "iwr6843"
        (paired / "iwr6843_1_002.partial.l3dump").write_bytes(b"part")
        progress = ts.arm_progress(tmp_path, params())
        assert progress["radar_dumps"] == 2

    def test_missing_radar_dumps_is_a_named_problem(self, tmp_path):
        root = ts.tester_root(tmp_path, "20260922-name")
        _write_session(root, "arm1", ["ok", "ok"], dumps=0)
        progress = ts.arm_progress(tmp_path, params())
        assert any("l3dump" in p for p in progress["problems"])

    def test_overview_lists_every_arm_with_its_gain_and_progress(self, tmp_path):
        ts.write_arm_state(tmp_path, params(arm_id="arm2"), gain=6.0, light_index=0.2)
        overview = ts.study_overview(tmp_path, "20260922-name")
        by_id = {a["arm_id"]: a for a in overview["arms"]}
        assert overview["club"] == "7-iron"
        assert by_id["arm2"]["gain"] == 6.0 and by_id["arm2"]["light_index"] == 0.2
        assert by_id["arm1"]["gain"] is None

    def test_overview_carries_the_screens_light_flags(self, tmp_path):
        # wiring audit T1: the page had "too bright" text the overview never sent
        ts.write_arm_state(
            tmp_path,
            params(arm_id="arm5"),
            gain=1.0,
            lighting_required=False,
            too_bright=True,
            mixed_light=False,
            gain_at_300_equivalent=0.45,
            light_index=None,
        )
        arm5 = next(
            a for a in ts.study_overview(tmp_path, "20260922-name")["arms"] if a["arm_id"] == "arm5"
        )
        assert arm5["too_bright"] is True
        assert arm5["mixed_light"] is False
        assert arm5["gain_at_300_equivalent"] == 0.45


class TestPackage:
    def test_bundle_carries_every_arm_state(self, tmp_path):
        ts.write_arm_state(tmp_path, params(arm_id="arm1"), gain=4.0)
        ts.write_arm_state(tmp_path, params(arm_id="arm2"), gain=6.0)
        built = session_bundle.build_bundle(tmp_path, "20260922-name", viewer=None, provenance={})
        with zipfile.ZipFile(built["path"]) as bundle:
            names = bundle.namelist()
            assert any(n.endswith("arm1/arm.json") for n in names)
            saved = json.loads(bundle.read(next(n for n in names if n.endswith("arm2/arm.json"))))
        assert saved["gain"] == 6.0
        assert saved["club"] == "7-iron"
        assert saved["exposure_us"] == 175

    def test_bundle_carries_rotating_tester_server_diagnostics(self, tmp_path):
        ts.write_arm_state(tmp_path, params(arm_id="arm1"), gain=4.0)
        (tmp_path / ts.SERVER_LOG_NAME).write_bytes(b"tester alive\n")
        (tmp_path / f"{ts.SERVER_LOG_NAME}.1").write_bytes(b"prior run\n")

        built = session_bundle.build_bundle(tmp_path, "20260922-name", viewer=None, provenance={})

        with zipfile.ZipFile(built["path"]) as bundle:
            names = bundle.namelist()
            current = next(name for name in names if name.endswith("diagnostics/tester-server.log"))
            prior = next(name for name in names if name.endswith("diagnostics/tester-server.log.1"))
            assert bundle.read(current) == b"tester alive\n"
            assert bundle.read(prior) == b"prior run\n"


def _job(root, tester, **fields):
    path = review_routes.job_path(root, tester)
    path.parent.mkdir(parents=True, exist_ok=True)
    job = {"state": "running", "updated_at": datetime.now(timezone.utc).isoformat(), "pid": 1}
    job.update(fields)
    path.write_text(json.dumps(job), encoding="utf-8")


class TestSessionReviewWorkflow:
    """Capture tree -> one click -> background analysis -> review -> bundle, across a restart."""

    def _wait_for(self, client, tester, deadline_s=180.0):
        deadline = time.monotonic() + deadline_s
        while time.monotonic() < deadline:
            body = client.get(f"/api/tester/analysis?tester_id={tester}").get_json()
            if body["state"] not in ("running", "never_run"):
                return body
            time.sleep(0.25)
        raise AssertionError("analysis did not finish")

    def test_one_click_analysis_runs_in_the_background_and_survives_a_new_server(self, tmp_path):
        root = capture_tree(tmp_path)
        first = eligible_app(sessions_root=root, rig_geometry=RIG).test_client()
        started = time.monotonic()
        response = first.post("/api/tester/analysis", json={"tester_id": TESTER})
        assert response.status_code == 202, response.get_json()
        assert time.monotonic() - started < 2.0
        assert response.get_json()["job"]["action"] == "analyze"

        reconnected = eligible_app(sessions_root=root, rig_geometry=RIG).test_client()
        seen = reconnected.get(f"/api/tester/analysis?tester_id={TESTER}").get_json()
        assert seen["state"] in ("running", "complete", "never_run")
        finished = self._wait_for(reconnected, TESTER)
        assert finished["state"] == "complete", finished
        assert finished["job"]["shots_total"] == 2
        assert finished["review_ready"] is True

        review = reconnected.get(f"/api/tester/session-review?tester_id={TESTER}").get_json()
        attempt = review["attempts"][0]
        preview = attempt["evidence"]["preview_frames"]["trigger"]
        frame = reconnected.get(
            f"/api/tester/session-review/file?tester_id={TESTER}&path={preview}"
        )
        assert frame.status_code == 200 and frame.data.startswith(b"P5")
        photo = attempt["evidence"]["impact_photo"]
        assert reconnected.get(
            f"/api/tester/session-review/file?tester_id={TESTER}&path={photo}"
        ).data.startswith(b"P5")

        download = reconnected.get(f"/api/tester/package?tester_id={TESTER}")
        assert download.status_code == 200
        bundle = tmp_path / "downloaded.zip"
        bundle.write_bytes(download.data)
        manifest = session_bundle.validate_bundle(bundle)
        assert manifest["tester_id"] == TESTER
        assert finished["latest_bundle"]["sha256"] == hashlib.sha256(download.data).hexdigest()
        status = reconnected.get(
            f"/api/tester/status?tester_id={TESTER}&arm_id=arm5&environment=indoors"
        ).get_json()
        assert status["analysis"]["latest_bundle"]["name"] == finished["latest_bundle"]["name"]

    @pytest.mark.parametrize(
        "path",
        [
            "../secret.json",
            "pilot-1/../other/x.json",
            "other-tester/analysis/session_review.json",
            "pilot-1/arm5/paired/run-01/iwr6843/iwr_001.l3dump",
            "/pilot-1/impact/camera_001.pgm",
            "pilot-1\\impact\\camera_001.pgm",
        ],
    )
    def test_review_files_are_confined_to_the_tester_and_to_review_types(self, tmp_path, path):
        root = capture_tree(tmp_path)
        client = eligible_app(sessions_root=root, rig_geometry=RIG).test_client()
        response = client.get(
            "/api/tester/session-review/file", query_string={"tester_id": TESTER, "path": path}
        )
        assert response.status_code in (400, 404)

    def test_capture_is_refused_while_an_analysis_is_alive(self, tmp_path):
        root = capture_tree(tmp_path)
        _job(root, TESTER)
        client = eligible_app(sessions_root=root, rig_geometry=RIG).test_client()
        run = client.post(
            "/api/tester/run",
            json={
                "tester_id": TESTER,
                "arm_id": "arm5",
                "environment": "indoors",
                "action": "preflight",
            },
        )
        assert run.status_code == 409
        assert "analysis" in run.get_json()["error"]
        again = client.post("/api/tester/analysis", json={"tester_id": TESTER})
        assert again.status_code == 409

    def test_a_job_without_a_heartbeat_reads_as_interrupted_and_can_resume(self, tmp_path):
        root = capture_tree(tmp_path)
        _job(root, TESTER, updated_at="2026-09-24T00:00:00+00:00")
        client = eligible_app(sessions_root=root, rig_geometry=RIG).test_client()
        body = client.get(f"/api/tester/analysis?tester_id={TESTER}").get_json()
        assert body["state"] == "interrupted"
        assert "finished shots are reused" in body["reason"]
        assert review_routes.analysis_running(root) is None

    def test_analysis_is_refused_while_a_capture_runs(self, tmp_path):
        class BusyManager(ts.TesterJobManager):
            def status(self):
                return {"state": "running", "action": "ladder", "message": "busy", "output": []}

        root = capture_tree(tmp_path)
        client = eligible_app(sessions_root=root, rig_geometry=RIG, manager=BusyManager())
        response = client.test_client().post("/api/tester/analysis", json={"tester_id": TESTER})
        assert response.status_code == 409
        assert not review_routes.job_path(root, TESTER).exists()

    def test_the_offline_viewer_downloads_as_review_html(self, tmp_path):
        client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client()
        response = client.get("/api/tester/review-viewer")
        assert response.status_code == 200
        assert "filename=review.html" in response.headers["Content-Disposition"]
        assert b"<title>Session review</title>" in response.data

    def test_unknown_or_empty_testers_are_refused(self, tmp_path):
        client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client()
        assert client.post("/api/tester/analysis", json={"tester_id": "../x"}).status_code == 400
        assert client.post("/api/tester/analysis", json={"tester_id": "nobody"}).status_code == 404
        assert client.get("/api/tester/package?tester_id=nobody").status_code == 404


class TestApp:
    def test_page_arms_and_status_are_served(self, tmp_path):
        client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client()
        page = client.get("/")
        assert page.status_code == 200
        assert page.headers["Server-Timing"].startswith("app;dur=")
        arms = client.get("/api/tester/arms").get_json()
        assert [a["arm_id"] for a in arms["arms"]] == [
            "arm1",
            "arm2",
            "arm3",
            "arm4",
            "arm5",
            "arm6",
        ]
        response = client.post(
            "/api/tester/status",
            json={
                "tester_id": "20260922-name",
                "arm_id": "arm1",
                "environment": "indoors",
            },
        )
        assert response.status_code == 200
        body = response.get_json()
        assert body["available"] is True
        assert len(body["study"]["arms"]) == len(ts.ARMS)

    def test_the_run_route_forwards_and_validates_the_reset_record(self, tmp_path):
        class RecordingManager:
            def __init__(self):
                self.commands = None

            def status(self):
                return {"state": "idle", "action": None, "message": "Ready"}

            def start(self, _action, commands, _log_path, on_finish=None, **_kwargs):
                self.commands = commands

        manager = RecordingManager()
        client = eligible_app(
            sessions_root=tmp_path, rig_geometry=RIG, manager=manager
        ).test_client()
        body = {
            "tester_id": "20260922-name",
            "arm_id": "arm5",
            "environment": "indoors",
            "action": "preflight",
        }

        refused = client.post("/api/tester/run", json={**body, "operator_reset": "yes"})
        accepted = client.post("/api/tester/run", json={**body, "operator_reset": True})

        assert refused.status_code == 400
        assert accepted.status_code == 202
        assert list(manager.commands[0][-2:]) == ["--operator-reset", "pressed"]

    def test_normal_tester_setup_is_blocked_until_iwr_cli_preflight_passes(self, tmp_path):
        class ImmediatePreflight:
            def __init__(self):
                self._status = {"state": "idle", "action": None, "message": "Ready"}

            def status(self):
                return dict(self._status)

            def start(self, action, _commands, _log_path, on_finish=None, **_kwargs):
                self._status = {"state": "complete", "action": action, "message": "Complete"}
                if on_finish:
                    on_finish(action, 0)

        app = eligible_app(
            sessions_root=tmp_path,
            rig_geometry=RIG,
            manager=ImmediatePreflight(),
            require_iwr_preflight=True,
        )
        client = app.test_client()
        query = {"tester_id": "20260922-name"}

        before = client.get("/api/tester/setup-eligibility", query_string=query).get_json()
        assert before["eligible"] is False
        # all four sensors (19 Oct): each one Check the unit reads waits for it
        assert before["blockers"] == [
            {"id": sensor, "reason": "not checked yet", "remedy": "Tap Check the unit (step 2)."}
            for sensor in ("ops243", "camera", "iwr6843_cli")
        ]

        response = client.post(
            "/api/tester/run",
            json={**query, "arm_id": "arm5", "environment": "indoors", "action": "preflight"},
        )
        assert response.status_code == 202
        after = client.get("/api/tester/setup-eligibility", query_string=query).get_json()
        assert after["eligible"] is True
        assert next(check for check in after["checks"] if check["id"] == "iwr6843_cli") == {
            "id": "iwr6843_cli",
            "label": "Ranging radar (IWR6843)",
            "status": "pass",
            "reason": None,
            "remedy": None,
        }

    def test_swings_before_gain_returns_409_with_the_reason(self, tmp_path):
        client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client()
        response = client.post(
            "/api/tester/run",
            json={
                "tester_id": "20260922-name",
                "arm_id": "arm1",
                "environment": "indoors",
                "action": "swings",
            },
        )
        assert response.status_code == 409
        assert "gain step" in response.get_json()["error"]

    def test_invalid_request_returns_400(self, tmp_path):
        client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client()
        response = client.post("/api/tester/status", json={"tester_id": "../x"})
        assert response.status_code == 400

    def test_a_second_concurrent_action_is_refused(self, tmp_path):
        class BusyManager(ts.TesterJobManager):
            def status(self):
                return {"state": "running", "action": "swings", "message": "busy", "output": []}

            def start(self, action, commands, log_path, on_finish=None):
                raise RuntimeError("another action is already running")

        client = eligible_app(
            sessions_root=tmp_path, rig_geometry=RIG, manager=BusyManager()
        ).test_client()
        response = client.post(
            "/api/tester/run",
            json={
                "tester_id": "20260922-name",
                "arm_id": "arm1",
                "environment": "indoors",
                "action": "preflight",
            },
        )
        assert response.status_code == 409


class TestRunsAndTape:
    def test_swings_collect_raw_evidence_without_a_taped_distance(self, tmp_path):
        screened(tmp_path, params())
        command = ts.action_commands("swings", params(), tmp_path, RIG, tester_setup=TESTER_SETUP)[
            0
        ][0]
        assert command[command.index("--setup-file") + 1].endswith(ts.SETUP_FILE)
        assert not [token for token in command if token.startswith("--iwr6843-tee")]

    def test_optional_tape_is_validation_truth_not_a_runtime_override(self, tmp_path):
        p = params(tee_mm=1524)
        screened(tmp_path, p)
        command = ts.action_commands("swings", p, tmp_path, RIG, tester_setup=TESTER_SETUP)[0][0]
        assert command[command.index("--setup-file") + 1].endswith(ts.SETUP_FILE)
        assert not [token for token in command if token.startswith("--iwr6843-tee")]

    def test_a_distance_outside_the_room_is_refused(self):
        with pytest.raises(ValueError, match="radar-to-ball"):
            params(tee_mm=120)

    def test_each_capture_run_gets_its_own_folder(self, tmp_path):
        p = params(tee_mm=1524)
        screened(tmp_path, p)
        root = ts.arm_directory(tmp_path, p)
        (root / "paired" / "run-01").mkdir(parents=True)
        commands, _ = ts.action_commands("swings", p, tmp_path, RIG, tester_setup=TESTER_SETUP)
        assert commands[0][commands[0].index("--log-dir") + 1].endswith("run-02")

    def test_progress_sums_every_run(self, tmp_path):
        root = ts.tester_root(tmp_path, "20260922-name")
        _write_session(root, "arm1", ["ok", "ok", "low_light"], run="run-01")
        _write_session(root, "arm1", ["ok", "ok", "ok"], run="run-02")
        progress = ts.arm_progress(tmp_path, params())
        assert progress["runs"] == 2
        assert progress["attempted"] == 6 and progress["accepted"] == 5
        assert progress["complete"] is True

    def test_the_radar_port_can_be_overridden_per_unit(self, tmp_path):
        p = params(tee_mm=1524)
        screened(tmp_path, p)
        commands, _ = ts.action_commands(
            "swings",
            p,
            tmp_path,
            RIG,
            radar_port="/dev/ttyACM0",
            tester_setup=TESTER_SETUP,
        )
        assert commands[0][commands[0].index("--radar-port") + 1] == "/dev/ttyACM0"


class TestSolvedRange:
    def test_the_gain_screen_frame_solves_range_beside_the_tape(self, tmp_path):
        arm = ts.ARMS["arm1"]
        run = tmp_path / "gain" / "20260922_120000"
        run.mkdir(parents=True)
        (run / "results.json").write_text("[]")
        image = np.full((200, 320), 110, dtype=np.uint8)
        yy, xx = np.mgrid[0:200, 0:320]
        image[np.hypot(xx - 160, yy - 144) <= 6.0] = 230
        with (run / "exp0300_gain6_median.pgm").open("wb") as handle:
            handle.write(b"P5\n320 200\n255\n")
            handle.write(image.tobytes())
        solved = ts.solved_range(tmp_path, arm, {"gain": 6.0}, RIG)
        # 466.67 px focal x 42.7 mm over a ~12 px ball, slightly off-axis
        assert solved["solved_range_m"] == pytest.approx(1.66, abs=0.05)
        assert solved["solved_ball_diameter_px"] == pytest.approx(12.0, abs=0.5)

    @staticmethod
    def _screen_with_ball(tmp_path, x=160, y=144, radius=6.0):
        run = tmp_path / "gain" / "20260922_120000"
        run.mkdir(parents=True)
        (run / "results.json").write_text("[]")
        image = np.full((200, 320), 110, dtype=np.uint8)
        yy, xx = np.mgrid[0:200, 0:320]
        image[np.hypot(xx - x, yy - y) <= radius] = 230
        with (run / "exp0300_gain6_median.pgm").open("wb") as handle:
            handle.write(b"P5\n320 200\n255\n")
            handle.write(image.tobytes())

    def test_a_blob_nothing_tied_to_the_setup_ball_is_never_called_clean(self, tmp_path):
        """P6-6: Outdoors-test-5 marked 0.63 m 'clean', solved on a cloth or spare balls."""
        self._screen_with_ball(tmp_path)

        solved = ts.solved_range(tmp_path, ts.ARMS["arm1"], {"gain": 6.0}, RIG)

        assert solved["solved_range_m"] is not None
        assert solved["solved_range_note"] != "clean"
        assert "setup" in solved["solved_range_note"]

    def test_the_setup_ball_it_matches_makes_it_clean(self, tmp_path):
        self._screen_with_ball(tmp_path)

        solved = ts.solved_range(
            tmp_path,
            ts.ARMS["arm1"],
            {"gain": 6.0},
            RIG,
            setup_ball={"x": 161.0, "y": 144.0, "diameter_px": 12.5},
        )

        assert solved["solved_range_note"] == "clean"

    def test_a_blob_away_from_the_setup_ball_says_it_is_another_object(self, tmp_path):
        self._screen_with_ball(tmp_path)

        solved = ts.solved_range(
            tmp_path,
            ts.ARMS["arm1"],
            {"gain": 6.0},
            RIG,
            setup_ball={"x": 100.0, "y": 150.0, "diameter_px": 12.0},
        )

        assert solved["solved_range_note"] != "clean"
        assert "not the setup's ball" in solved["solved_range_note"]

    def test_no_ball_is_a_reason_not_an_exception(self, tmp_path):
        run = tmp_path / "gain" / "20260922_120000"
        run.mkdir(parents=True)
        (run / "results.json").write_text("[]")
        with (run / "exp0300_gain6_median.pgm").open("wb") as handle:
            handle.write(b"P5\n320 200\n255\n" + bytes(320 * 200))
        solved = ts.solved_range(tmp_path, ts.ARMS["arm1"], {"gain": 6.0}, RIG)
        assert solved["solved_range_m"] is None and solved["solved_range_note"]


class FakeRequest:
    def __init__(self, width, height, value):
        # PiSP hands R8 over as R16: the luminance byte is the high byte
        self.raw = np.zeros((height, width * 2), np.uint8)
        self.raw[:, 1::2] = value

    def make_array(self, name):
        assert name == "raw"
        return self.raw

    def get_metadata(self):
        return {"ExposureTime": 280, "AnalogueGain": 4.0}

    def release(self):
        pass


class FakeCamera:
    opened = 0

    def __init__(self):
        FakeCamera.opened += 1
        self.config = None
        self.controls = []
        self.closed = False

    def create_video_configuration(self, **kwargs):
        return kwargs

    def configure(self, config):
        self.config = config

    def start(self):
        pass

    def set_controls(self, controls):
        self.controls.append(controls)

    def capture_request(self):
        time.sleep(0.002)
        size = self.config["raw"]["size"]
        return FakeRequest(size[0], size[1], 40)

    def stop(self):
        pass

    def close(self):
        self.closed = True


def _wait(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class TestLiveView:
    def setup_method(self):
        FakeCamera.opened = 0
        self.cameras = []

        def factory():
            camera = FakeCamera()
            self.cameras.append(camera)
            return camera

        self.live = ts.LiveView(camera_factory=factory)

    def teardown_method(self):
        self.live.stop()

    def test_it_streams_the_arms_mode_at_the_requested_exposure(self):
        self.live.start(ts.ARMS["arm1"], 300, 4.0, black_floor=31.7)
        assert _wait(lambda: self.live.snapshot()[0] is not None)
        image, status = self.live.snapshot()
        assert image.shape == (200, 320) and int(image.mean()) == 40
        config = self.cameras[0].config
        assert config["raw"] == {"size": (320, 200), "format": "R8"}
        assert config["controls"]["ExposureTime"] == 300
        assert config["controls"]["AeEnable"] is False
        # the arm's own frame rate, so each frame is exposed as a capture would be
        assert config["controls"]["FrameDurationLimits"] == (2222, 2222)
        assert status["applied"] == {"exposure_us": 280, "gain": 4.0}
        assert status["stats"]["above_floor"] == pytest.approx(8.3)

    def test_changing_exposure_does_not_reopen_the_camera(self):
        self.live.start(ts.ARMS["arm1"], 300, 4.0)
        assert _wait(lambda: self.live.snapshot()[0] is not None)
        self.live.start(ts.ARMS["arm1"], 87, 12.0)
        assert _wait(lambda: self.cameras[0].controls)
        assert FakeCamera.opened == 1
        assert self.cameras[0].controls[-1]["ExposureTime"] == 87
        assert self.cameras[0].controls[-1]["AnalogueGain"] == 12.0

    def test_each_analysis_frame_carries_its_applied_controls(self):
        received = []

        def analyzer(frames, _observation_id, applied_controls=()):
            received.append((len(frames), list(applied_controls)))
            return {"status": "not_found", "selected": None}

        self.live.start(ts.ARMS["arm1"], 300, 4.0, analyzer=analyzer)
        assert _wait(lambda: received)

        count, applied = received[0]
        assert applied == [(280, 4.0)] * count
        assert self.live.capture_context_snapshot()["applied_controls"]

    def test_the_box_analyzer_receives_its_input_delivery_time(self):
        received = []

        class TimedBox(ts.BoxBallLocator):
            def __init__(self):
                pass

            def __call__(self, _frames, _sequence, _applied=None, *, observed_at=None):
                received.append(observed_at)
                return {"status": "not_found", "selected": None}

        started = time.monotonic()
        self.live.start(ts.ARMS["arm1"], 300, 4.0, analyzer=TimedBox())
        assert _wait(lambda: received)
        assert received[0] is not None
        assert started <= received[0] <= time.monotonic()

    def test_changing_controls_restarts_analysis_from_fresh_frames(self):
        self.live.start(ts.ARMS["arm1"], 300, 4.0)
        assert _wait(lambda: len(self.live.recent_applied_controls()) >= 3)

        self.live.change_controls(500, 8.0)

        assert _wait(lambda: self.cameras[0].controls)
        assert self.cameras[0].controls[-1]["ExposureTime"] == 500
        assert self.cameras[0].controls[-1]["AnalogueGain"] == 8.0
        assert FakeCamera.opened == 1

    def test_a_stale_analyzer_cannot_change_the_new_runs_controls(self):
        current = lambda *_args: {"status": "not_found", "selected": None}  # noqa: E731
        stale = object()
        self.live.start(ts.ARMS["arm1"], 300, 4.0, analyzer=current)
        assert _wait(lambda: self.live.snapshot()[0] is not None)

        self.live.change_controls(900, 8.0, owner=stale)
        time.sleep(0.05)

        assert all(item.get("ExposureTime") != 900 for item in self.cameras[0].controls)

    def test_a_control_change_is_judged_well_inside_the_steady_cadence(self):
        calls = []

        def analyzer(_frames, _observation_id, _applied_controls=()):
            calls.append(time.monotonic())
            return {"status": "not_found", "selected": None}

        self.live.start(ts.ARMS["arm1"], 300, 4.0, analyzer=analyzer)
        assert _wait(lambda: calls)
        changed_at = time.monotonic()
        self.live.change_controls(500, 8.0, owner=analyzer)

        assert _wait(lambda: any(at > changed_at for at in calls), timeout=2.0)
        first_after = min(at for at in calls if at > changed_at)
        assert first_after - changed_at < ts.LIVE_BALL_EVERY_S * 0.8

    def test_changing_controls_requires_a_running_camera(self):
        with pytest.raises(RuntimeError, match="not running"):
            self.live.change_controls(500, 8.0)

    def test_a_long_look_lengthens_the_frame_not_the_mode(self):
        controls = ts.live_controls(ts.ARMS["arm1"], 10000, 2.0)
        assert controls["FrameDurationLimits"] == (10200, 10200)

    def test_another_arm_reopens_in_its_mode_and_stop_releases_the_camera(self):
        self.live.start(ts.ARMS["arm1"], 300, 4.0)
        assert _wait(lambda: self.live.snapshot()[0] is not None)
        self.live.start(ts.ARMS["arm5"], 300, 4.0)
        assert _wait(lambda: len(self.cameras) == 2 and self.cameras[1].config is not None)
        assert self.cameras[0].closed
        assert self.cameras[1].config["raw"]["size"] == (1280, 800)
        self.live.stop()
        assert self.cameras[1].closed and not self.live.running

    def test_slow_old_analyzer_cannot_publish_after_stop_and_restart(self, monkeypatch):
        monkeypatch.setattr(ts, "LIVE_BALL_EVERY_S", 0.01)
        monkeypatch.setattr(ts, "LIVE_THREAD_JOIN_TIMEOUT_S", 0.01)
        old_started = threading.Event()
        release_old = threading.Event()

        def slow_analyzer(_frames, _observation_id, _applied_controls=()):
            old_started.set()
            release_old.wait(timeout=2.0)
            return {"status": "selected", "selected": {"x_px": 10.0}}

        def current_analyzer(_frames, observation_id, _applied_controls=()):
            return {
                "status": "selected",
                "selected": {"x_px": 25.0},
                "observation_id": observation_id,
            }

        self.live.start(ts.ARMS["arm1"], 300, 4.0, analyzer=slow_analyzer)
        assert old_started.wait(timeout=2.0)
        self.live.stop()
        self.live.start(ts.ARMS["arm1"], 300, 4.0, analyzer=current_analyzer)
        assert _wait(
            lambda: (
                (self.live.snapshot()[1].get("association") or {}).get("selected") == {"x_px": 25.0}
            )
        )

        release_old.set()
        time.sleep(0.05)

        assert self.live.snapshot()[1]["association"]["selected"] == {"x_px": 25.0}

    def test_hung_capture_prevents_overlapping_camera_reopen(self, monkeypatch):
        monkeypatch.setattr(ts, "LIVE_THREAD_JOIN_TIMEOUT_S", 0.01)
        capture_entered = threading.Event()
        release_capture = threading.Event()
        cameras = []

        class BlockingCamera(FakeCamera):
            def capture_request(self):
                capture_entered.set()
                release_capture.wait(timeout=2.0)
                return super().capture_request()

        def factory():
            camera = BlockingCamera()
            cameras.append(camera)
            return camera

        live = ts.LiveView(camera_factory=factory)
        try:
            live.start(ts.ARMS["arm1"], 300, 4.0)
            assert capture_entered.wait(timeout=2.0)
            capture_thread = live._thread  # pylint: disable=protected-access

            live.stop()
            assert capture_thread is not None and capture_thread.is_alive()
            with pytest.raises(
                RuntimeError, match="previous live camera capture is still stopping"
            ):
                live.start(ts.ARMS["arm5"], 300, 4.0)
            assert len(cameras) == 1

            release_capture.set()
            assert _wait(lambda: not capture_thread.is_alive())
            live.start(ts.ARMS["arm5"], 300, 4.0)
            assert _wait(lambda: len(cameras) == 2 and live.running)
        finally:
            release_capture.set()
            live.stop()

    def test_a_camera_error_is_shown_not_raised(self):
        def broken():
            raise IndexError("list index out of range")

        live = ts.LiveView(camera_factory=broken)
        live.start(ts.ARMS["arm1"], 300, 4.0)
        assert _wait(lambda: live.snapshot()[1]["error"])
        assert "IndexError" in live.snapshot()[1]["error"]


class TestFrameEncoding:
    def test_png_holds_the_frame_exactly(self):
        image = (np.arange(200 * 320) % 251).astype(np.uint8).reshape(200, 320)
        png = ts.encode_png(image)
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", png[16:24])
        assert (width, height) == (320, 200)
        idat = png[png.index(b"IDAT") + 4 : png.index(b"IEND") - 8]
        rows = np.frombuffer(zlib.decompress(idat), np.uint8).reshape(200, 321)
        assert (rows[:, 0] == 0).all()
        assert np.array_equal(rows[:, 1:], image)

    def test_boost_spreads_a_dark_frame_over_the_full_range(self):
        rng = np.random.default_rng(0)
        dark = (32 + rng.integers(0, 12, (200, 320))).astype(np.uint8)
        stretched = ts.boost(dark)
        assert stretched.min() == 0 and stretched.max() == 255


def _level_tilt():
    """A still, level LIS3DH: placements refuse to range without a pitch (S10)."""
    tilt = ts.EnclosureTilt(RIG, service_factory=lambda: FakeTiltService(0.0))
    tilt.start()
    return tilt


class TestLiveEndpoints:
    def _client(self, tmp_path, manager=None):
        live = ts.LiveView(camera_factory=FakeCamera)
        app = eligible_app(
            sessions_root=tmp_path,
            rig_geometry=RIG,
            manager=manager,
            live_view=live,
            tilt=_level_tilt(),
        )
        return app.test_client(), live

    def test_start_serve_and_stop(self, tmp_path):
        client, live = self._client(tmp_path)
        body = {"tester_id": "20260922-name", "arm_id": "arm3", "environment": "indoors"}
        assert client.post("/api/tester/live", json={**body, "gain": 12}).status_code == 200
        assert _wait(lambda: live.snapshot()[0] is not None)
        for view in ("raw", "boost"):
            frame = client.get(f"/api/tester/live.png?view={view}")
            assert frame.status_code == 200 and frame.mimetype == "image/png"
        assert client.get("/api/tester/live").get_json()["requested"]["exposure_us"] == 87
        client.post("/api/tester/live", json={"action": "stop"})
        assert not live.running

    def test_no_frame_yet_is_503(self, tmp_path):
        client, _live = self._client(tmp_path)
        assert client.get("/api/tester/live.png").status_code == 503

    def test_the_live_view_records_the_mode_s_sensor_limits(self, tmp_path):
        """13 Oct: the ladder's shortest rungs wait for the sensor's own minimum."""
        from openflight.camera.study_ladder import recorded_sensor_limits  # noqa: PLC0415

        class LimitedCamera(FakeCamera):
            camera_controls = {"ExposureTime": (4, 3_000, 300), "AnalogueGain": (1.0, 15.9375, 1)}

        path = tmp_path / "camera-sensor-limits.json"
        live = ts.LiveView(camera_factory=LimitedCamera)
        app = eligible_app(
            sessions_root=tmp_path,
            rig_geometry=RIG,
            live_view=live,
            tilt=_level_tilt(),
            sensor_limits_path=path,
        )
        client = app.test_client()
        body = {"tester_id": "20260922-name", "arm_id": "arm6", "environment": "indoors"}
        assert client.post("/api/tester/live", json={**body, "gain": 2}).status_code == 200
        assert _wait(lambda: recorded_sensor_limits(path, 640, 400) is not None)
        client.post("/api/tester/live", json={"action": "stop"})

        recorded = recorded_sensor_limits(path, 640, 400)
        assert recorded["exposure_min_us"] == 4
        assert recorded["recorded_by"] == "tester_live_view"
        assert "lens_id" in recorded  # the unit's lens choice (none chosen here)

    def test_overlay_preserves_raw_brightness_and_marks_the_detected_ball(self, tmp_path):
        image = np.zeros((40, 60), dtype=np.uint8)

        class StaticLive:
            running = True

            @staticmethod
            def snapshot():
                return image, {"ball": {"found": True, "x": 30.0, "y": 20.0, "diameter_px": 12.0}}

        app = eligible_app(sessions_root=tmp_path, rig_geometry=RIG, live_view=StaticLive())
        response = app.test_client().get("/api/tester/live.png?view=overlay")

        assert response.status_code == 200
        idat = response.data[response.data.index(b"IDAT") + 4 : response.data.index(b"IEND") - 8]
        rows = np.frombuffer(zlib.decompress(idat), np.uint8).reshape(40, 61)
        overlay = rows[:, 1:]
        assert overlay[20, 30] == 0
        assert overlay[20, 38] == 255
        assert np.count_nonzero(overlay) > 0

    def test_guided_ambiguous_association_draws_no_legacy_confident_ring(self, tmp_path):
        image = np.zeros((40, 60), dtype=np.uint8)

        class StaticLive:
            running = True

            @staticmethod
            def snapshot():
                return image, {
                    "association": {"status": "ambiguous", "selected": None},
                    "ball": {"found": True, "x": 30.0, "y": 20.0, "diameter_px": 12.0},
                }

        app = eligible_app(sessions_root=tmp_path, rig_geometry=RIG, live_view=StaticLive())
        response = app.test_client().get("/api/tester/live.png?view=overlay")

        idat = response.data[response.data.index(b"IDAT") + 4 : response.data.index(b"IEND") - 8]
        rows = np.frombuffer(zlib.decompress(idat), np.uint8).reshape(40, 61)
        assert np.count_nonzero(rows[:, 1:]) == 0

    def test_guided_overlay_marks_the_exact_analyzed_median_not_a_newer_raw_frame(self, tmp_path):
        raw = np.full((40, 60), 100, dtype=np.uint8)
        analyzed = np.full((40, 60), 20, dtype=np.uint8)
        association = {
            "status": "selected",
            "selected": {"x_px": 30.0, "y_px": 20.0, "diameter_px": 12.0},
        }

        class StaticLive:
            running = True

            @staticmethod
            def snapshot():
                return raw, {"association": association, "ball": None}

            @staticmethod
            def analyzed_snapshot():
                return analyzed, association

        app = eligible_app(sessions_root=tmp_path, rig_geometry=RIG, live_view=StaticLive())
        response = app.test_client().get("/api/tester/live.png?view=overlay")

        idat = response.data[response.data.index(b"IDAT") + 4 : response.data.index(b"IEND") - 8]
        rows = np.frombuffer(zlib.decompress(idat), np.uint8).reshape(40, 61)
        overlay = rows[:, 1:]
        assert overlay[20, 30] == 20
        assert overlay[20, 38] == 255

    def test_general_stop_closes_a_standalone_live_view(self, tmp_path):
        client, live = self._client(tmp_path)
        body = {"tester_id": "20260922-name", "arm_id": "arm1", "environment": "indoors"}
        assert client.post("/api/tester/live", json=body).status_code == 200
        assert _wait(lambda: live.running)

        response = client.post("/api/tester/stop")

        assert response.status_code == 200
        assert response.get_json()["stopped"] is True
        assert not live.running

    def test_out_of_range_settings_are_refused(self, tmp_path):
        client, _live = self._client(tmp_path)
        body = {"tester_id": "20260922-name", "arm_id": "arm1", "environment": "indoors"}
        assert client.post("/api/tester/live", json={**body, "exposure_us": 5}).status_code == 400
        assert client.post("/api/tester/live", json={**body, "gain": 40}).status_code == 400

    def test_a_step_closes_the_live_view_to_free_the_camera(self, tmp_path):
        class Recorder(ts.TesterJobManager):
            def start(self, action, commands, log_path, on_finish=None):
                self.started = action

        manager = Recorder()
        client, live = self._client(tmp_path, manager)
        body = {"tester_id": "20260922-name", "arm_id": "arm1", "environment": "indoors"}
        client.post("/api/tester/live", json=body)
        assert _wait(lambda: live.running)
        assert client.post("/api/tester/run", json={**body, "action": "gain"}).status_code == 202
        assert manager.started == "gain" and not live.running

    def test_the_live_view_waits_for_a_running_step(self, tmp_path):
        class Busy(ts.TesterJobManager):
            def status(self):
                return {"state": "running", "action": "swings", "message": "busy", "output": []}

        client, live = self._client(tmp_path, Busy())
        body = {"tester_id": "20260922-name", "arm_id": "arm1", "environment": "indoors"}
        assert client.post("/api/tester/live", json=body).status_code == 409
        assert not live.running


def _ball_frames(ground, ball, n=5, width=320, height=200, diameter=12.0):
    frames = np.full((n, height, width), ground, np.uint8)
    yy, xx = np.mgrid[0:height, 0:width]
    frames[:, np.hypot(xx - width * 0.5, yy - height * 0.72) <= diameter / 2] = ball
    return frames


class TestLiveBall:
    def test_a_well_lit_ball_is_found_with_its_size_and_range(self):
        readout = ts.ball_readout(_ball_frames(110, 230), 466.6667)
        assert readout["found"] is True
        assert readout["diameter_px"] == pytest.approx(12.0, abs=1.0)
        # 466.67 px x 42.7 mm / 12 px
        assert readout["range_m"] == pytest.approx(1.66, abs=0.15)
        assert readout["ball_dn"] == 230 and readout["around_dn"] == 110
        assert readout["edge_dn_per_px"] > 0

    def test_a_dim_ball_is_found_by_its_contrast(self):
        # nowhere near saturation, but it stands out from the ground
        readout = ts.ball_readout(_ball_frames(40, 70), 466.6667)
        assert readout["found"] is True
        assert readout["diameter_px"] == pytest.approx(12.0, abs=1.5)

    def test_no_ball_says_why(self):
        readout = ts.ball_readout(_ball_frames(40, 40), 466.6667)
        assert readout["found"] is False and readout["reason"]

    def test_the_ring_sits_just_outside_the_ball(self):
        marked = ts.mark_ball(
            np.zeros((200, 320), np.uint8), {"x": 160.0, "y": 144.0, "diameter_px": 12.0}
        )
        assert marked[144, 168] == 255
        assert marked[144, 160] == 0

    def test_the_live_view_reports_the_detector_verdict(self):
        live = ts.LiveView(camera_factory=FakeCamera)
        live.start(ts.ARMS["arm1"], 300, 4.0)
        try:
            assert _wait(lambda: live.snapshot()[1]["ball"] is not None)
            ball = live.snapshot()[1]["ball"]
            # the fake camera's frame is a flat 40: nothing to find, and it says so
            assert ball["found"] is False and ball["reason"]
        finally:
            live.stop()


def _guided_result(*, status="selected", x=160.0, y=140.0, diameter=14.0, range_m=1.5):
    candidate = ReferenceBallRangeCandidate(
        x_px=x,
        y_px=y,
        diameter_px=diameter,
        area_px=150,
        size_point_lfu_m=(0.0, range_m, ts.BALL_DIAMETER_MM / 2000.0),
        size_radar_range_m=range_m,
        floor_camera_range_m=range_m,
        size_camera_range_m=range_m,
        floor_range_uncertainty_m=0.02,
        size_range_uncertainty_m=0.03,
        range_disagreement_m=0.0,
        consistency_sigma=0.0,
        source="calibrated_qualified",
        confidence="high",
        score=0.0,
        rejection_reason=None,
    )
    selected = candidate if status == "selected" else None
    candidates = (candidate,) if status != "not_found" else ()
    return ReferenceBallRangeResult(
        status, "high" if selected else "withheld", selected, candidates, {}
    )


def _guided_camera():
    return BallPlaneCamera.nominal(
        focal_px=466.6667,
        image_width_px=320,
        image_height_px=200,
        pitch_deg=0.0,
        roll_correction_deg=0.0,
        mirror_horizontal=False,
        camera_origin_lfu=(0.0, 0.0, 0.095),
        radar_origin_lfu=(0.0, -0.03, 0.051),
        angular_uncertainty_deg=0.1,
        focal_relative_uncertainty=0.01,
    )


def _guided_patch():
    """A patch covering the middle of the 320x200 test view (P8-2)."""
    return ts.ground_patch.PatchSearch(
        outline_px=((40.0, 190.0), (280.0, 190.0), (240.0, 90.0), (80.0, 90.0)),
        diameter_px=(4.0, 40.0),
        centre_lateral_m=0.0,
        half_size_m=0.305,
        radar_window_m=(0.5, 3.0),
    )


class TestGuidedRangeAnalyzer:
    def test_the_patch_search_has_no_range_prior_dependency(self, monkeypatch):
        calls = []

        def estimate(frames, camera, **kwargs):
            calls.append((frames.copy(), camera, kwargs))
            return _guided_result()

        monkeypatch.setattr(ts, "estimate_patch_ball", estimate)
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)
        patch = _guided_patch()

        result, analysis = ts._guided_camera_analysis(frames, _guided_camera(), patch)

        assert result.status == "selected"
        assert len(calls) == 1
        assert calls[0][2] == {
            "search": patch,
            "ball_center_height_m": ts.BALL_DIAMETER_MM / 2000.0,
            "height_independent": True,
        }
        assert analysis["method"] == "camera_image_box_size_range_v2"
        assert analysis["dependency_facts"] == {
            "iwr_range_used": False,
            "manual_range_used": False,
            "prior_canonical_range_used": False,
        }
        assert analysis["independent"] is True
        assert analysis["promotion_eligible"] is False
        assert analysis["discovery_mode"] == "whole_patch"
        assert analysis["search_region"] == "patch_outline"
        assert analysis["search_region_px"] == [40, 90, 281, 191]
        assert analysis["timing"]["clock"] == "host_performance_counter_duration"

    def test_there_is_no_search_without_a_patch(self):
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)
        orientation = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": 0.0}

        with pytest.raises(ValueError, match="only a confirmed patch"):
            ts._guided_camera_analysis(frames, _guided_camera(), None)
        with pytest.raises(ValueError, match="only a confirmed patch"):
            ts.GuidedRangeAnalyzer(_guided_camera(), orientation, lambda: orientation, None)

    def test_three_matching_analyses_over_one_second_enable_save_and_a_switch_resets(
        self, monkeypatch
    ):
        current = {"result": _guided_result()}
        monkeypatch.setattr(ts, "estimate_patch_ball", lambda *_args, **_kwargs: current["result"])
        orientation = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": 0.0}
        analyzer = ts.GuidedRangeAnalyzer(
            _guided_camera(), orientation, lambda: orientation, _guided_patch()
        )
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)

        assert analyzer.observe(frames, 1, observed_at=4.0)["stable_count"] == 1
        assert analyzer.observe(frames, 2, observed_at=4.5)["save_eligible"] is False
        ready = analyzer.observe(frames, 3, observed_at=5.0)
        assert ready["stable_count"] == 3
        assert ready["stable_span_s"] == 1.0
        assert ready["save_eligible"] is True

        current["result"] = _guided_result(x=200.0)
        reset = analyzer.observe(frames, 4, observed_at=6.0)
        assert reset["stable_count"] == 1
        assert reset["save_eligible"] is False

    def test_gradual_drift_cannot_chain_past_the_first_streak_observation(self, monkeypatch):
        current = {"result": _guided_result(x=160.0)}
        monkeypatch.setattr(ts, "estimate_patch_ball", lambda *_args, **_kwargs: current["result"])
        orientation = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": 0.0}
        analyzer = ts.GuidedRangeAnalyzer(
            _guided_camera(), orientation, lambda: orientation, _guided_patch()
        )
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)

        assert analyzer.observe(frames, 1, observed_at=1.0)["stable_count"] == 1
        current["result"] = _guided_result(x=162.5)
        assert analyzer.observe(frames, 2, observed_at=1.5)["stable_count"] == 2
        current["result"] = _guided_result(x=165.0)

        drifted = analyzer.observe(frames, 3, observed_at=2.0)

        assert drifted["stable_count"] == 1
        assert drifted["stable_span_s"] == 0.0
        assert drifted["save_eligible"] is False

    def test_repeated_analysis_of_one_frozen_window_does_not_advance_readiness(self, monkeypatch):
        monkeypatch.setattr(ts, "estimate_patch_ball", lambda *_args, **_kwargs: _guided_result())
        orientation = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": 0.0}
        analyzer = ts.GuidedRangeAnalyzer(
            _guided_camera(), orientation, lambda: orientation, _guided_patch()
        )
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)

        first = analyzer.observe(frames, 7, observed_at=1.0)
        frozen = analyzer.observe(frames, 7, observed_at=5.0)

        assert first["stable_count"] == frozen["stable_count"] == 1
        assert frozen["stable_span_s"] == 0.0
        assert frozen["save_eligible"] is False
        assert frozen["observation_id"] == 7

    @pytest.mark.parametrize("status", ["ambiguous", "not_found", "no_consistent_candidate"])
    def test_unsafe_association_never_draws_or_enables_save(self, monkeypatch, status):
        monkeypatch.setattr(
            ts,
            "estimate_patch_ball",
            lambda *_args, **_kwargs: _guided_result(status=status),
        )
        orientation = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": 0.0}
        analyzer = ts.GuidedRangeAnalyzer(
            _guided_camera(), orientation, lambda: orientation, _guided_patch()
        )
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)

        association = analyzer.observe(frames, 1, observed_at=1.0)

        assert association["status"] == status
        assert association["selected"] is None
        assert association["save_eligible"] is False
        assert association["stable_count"] == 0

    def test_pose_change_resets_readiness(self, monkeypatch):
        monkeypatch.setattr(ts, "estimate_patch_ball", lambda *_args, **_kwargs: _guided_result())
        orientation = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": 0.0}
        analyzer = ts.GuidedRangeAnalyzer(
            _guided_camera(), orientation, lambda: orientation, _guided_patch()
        )
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)
        for observation_id, observed_at in enumerate((1.0, 1.5, 2.0), start=1):
            assert (
                analyzer.observe(frames, observation_id, observed_at=observed_at)["status"]
                == "selected"
            )
        orientation["camera_pitch_deg"] = 1.0

        reset = analyzer.observe(frames, 4, observed_at=3.0)

        assert reset["save_eligible"] is False
        assert reset["stable_count"] == 0
        assert "pose changed" in reset["readiness_reason"]

    def test_save_promotes_only_a_matching_whole_patch_confirmation(self, monkeypatch):
        calls = []

        def estimate(_frames, _camera, **kwargs):
            calls.append(kwargs)
            return _guided_result()

        monkeypatch.setattr(ts, "estimate_patch_ball", estimate)
        orientation = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": 0.0}
        patch = _guided_patch()
        analyzer = ts.GuidedRangeAnalyzer(
            _guided_camera(), orientation, lambda: orientation, patch, follow=ts.BallFollowMemory()
        )
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)
        for observation_id, observed_at in enumerate((1.0, 1.5, 2.0), start=1):
            analyzer.observe(frames, observation_id, observed_at=observed_at)

        _result, analysis, reason = analyzer.analyze_for_save(frames, 3)

        assert reason is None
        # the live looks followed the ball; Save searched the whole patch again
        assert "roi" in calls[-2]
        # the whole patch's disk pass, fitting the stable ball and its close rivals (13 Oct)
        assert calls[-1] == {
            "search": patch,
            "ball_center_height_m": ts.BALL_DIAMETER_MM / 2000.0,
            "height_independent": True,
            "confirm_anchor": {"x_px": 160.0, "y_px": 140.0, "diameter_px": 14.0},
        }
        assert analysis["method"] == "camera_image_box_size_range_v2"
        assert analysis["save_search"] == "anchor_plus_close_rivals"
        assert analysis["analysis_role"] == "independent_save_confirmation"
        assert analysis["independent"] is True
        assert analysis["promotion_eligible"] is True
        assert analysis["promotion_rejection_reason"] is None
        assert analysis["dependency_facts"]["iwr_range_used"] is False
        assert analysis["search_region"] == "patch_outline"

    def test_a_live_pick_the_whole_patch_save_does_not_confirm_cannot_pass(self, monkeypatch):
        followed_hinge = _guided_result(x=80.0, y=105.0, range_m=1.5)
        whole_patch_ball = _guided_result(x=160.0, y=140.0, range_m=1.5)
        calls = []

        def estimate(_frames, _camera, **kwargs):
            calls.append(kwargs)
            return followed_hinge if "roi" in kwargs or len(calls) <= 3 else whole_patch_ball

        monkeypatch.setattr(ts, "estimate_patch_ball", estimate)
        orientation = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": 0.0}
        analyzer = ts.GuidedRangeAnalyzer(
            _guided_camera(), orientation, lambda: orientation, _guided_patch()
        )
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)
        for observation_id, observed_at in enumerate((1.0, 1.5, 2.0), start=1):
            readiness = analyzer.observe(frames, observation_id, observed_at=observed_at)
        assert readiness["save_eligible"] is True

        _result, analysis, reason = analyzer.analyze_for_save(frames, 3)

        assert reason == "the whole-patch search at Save does not confirm the stable live selection"
        assert analysis["status"] == "selected"
        assert analysis["selected"]["x_px"] == 160.0
        assert analysis["promotion_eligible"] is False
        assert analysis["promotion_rejection_reason"] == reason

    def test_live_looks_that_land_while_save_searches_do_not_make_the_save_frames_stale(
        self, monkeypatch
    ):
        # indoor-test-2 (30 Sept): Save's whole-patch search took 3.3 s on the
        # Pi, the live loop kept looking meanwhile, and Save was withheld as "older
        # than the stable camera observation" though its frames were the newest
        orientation = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": 0.0}
        analyzer = ts.GuidedRangeAnalyzer(
            _guided_camera(), orientation, lambda: orientation, _guided_patch()
        )
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)
        saving = {"active": False}

        def estimate(_frames, _camera, **_kwargs):
            if saving["active"]:
                saving["active"] = False
                analyzer.observe(frames, 6, observed_at=2.5)
            return _guided_result()

        monkeypatch.setattr(ts, "estimate_patch_ball", estimate)
        for observation_id, observed_at in enumerate((1.0, 1.5, 2.0), start=1):
            analyzer.observe(frames, observation_id, observed_at=observed_at)
        saving["active"] = True

        _result, analysis, reason = analyzer.analyze_for_save(frames, 3)

        assert reason is None
        assert analysis["promotion_eligible"] is True
        assert analysis["observation_id"] == 3

    def test_save_frames_older_than_the_readiness_it_was_pressed_on_are_still_refused(
        self, monkeypatch
    ):
        monkeypatch.setattr(ts, "estimate_patch_ball", lambda *_args, **_kwargs: _guided_result())
        orientation = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": 0.0}
        analyzer = ts.GuidedRangeAnalyzer(
            _guided_camera(), orientation, lambda: orientation, _guided_patch()
        )
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)
        for observation_id, observed_at in enumerate((1.0, 1.5, 2.0), start=4):
            analyzer.observe(frames, observation_id, observed_at=observed_at)

        _result, analysis, reason = analyzer.analyze_for_save(frames, 3)

        assert reason == "Save frames are older than the stable camera observation"
        assert analysis["promotion_eligible"] is False


class TestStaticExposureRigMoved:
    """Outdoors-test-8 (30 Sept): a roll blip ended the search as rig_moved for good."""

    @staticmethod
    def _controller(monkeypatch, pose):
        monkeypatch.setattr(ts, "estimate_patch_ball", lambda *_args, **_kwargs: _guided_result())
        frozen = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": -2.0}
        changes = []
        controller = ts.StaticExposureController(
            lambda: ts.GuidedRangeAnalyzer(
                _guided_camera(), frozen, lambda: dict(pose), _guided_patch()
            ),
            max_exposure_us=2000,
            change_controls=lambda exposure, gain, owner=None: changes.append((exposure, gain)),
            black_floor_dn=16.0,
        )
        return controller, changes

    @staticmethod
    def _look(controller, observation_id):
        # a finished search has no step: the camera keeps the controls it last applied
        step = controller._active_step()  # pylint: disable=protected-access
        if step is not None:
            controller.applied_in_test = step
        step = controller.applied_in_test
        frames = np.full((5, 200, 320), 70, dtype=np.uint8)
        return controller.observe(
            frames,
            observation_id,
            observed_at=float(observation_id),
            applied_controls=[(float(step.exposure_us), float(step.gain))] * 5,
        )

    def _move_rig(self, controller, pose, start_id):
        pose["roll_deg"] = -2.9
        for offset in range(SETTLE_LIMIT):
            self._look(controller, start_id + offset)
        assert controller.status()["status"] == "rig_moved"
        return start_id + SETTLE_LIMIT

    def test_the_search_restarts_by_itself_when_the_pose_comes_back(self, monkeypatch):
        pose = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": -2.0}
        controller, _changes = self._controller(monkeypatch, pose)
        step_before = controller.initial_step
        next_id = self._move_rig(controller, pose, 1)

        pose["roll_deg"] = -2.1
        self._look(controller, next_id)

        status = controller.status()
        assert status["status"] == "searching"
        assert controller._active_step() == step_before  # pylint: disable=protected-access
        assert status["invalidations"][-1]["reason"] == ts.POSE_RETURNED_RESTART_REASON

    def test_a_rig_that_stays_moved_is_not_restarted_and_says_why(self, monkeypatch):
        pose = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": -2.0}
        controller, _changes = self._controller(monkeypatch, pose)
        next_id = self._move_rig(controller, pose, 1)

        readiness = self._look(controller, next_id)

        assert controller.status()["status"] == "rig_moved"
        assert readiness["save_eligible"] is False
        assert readiness["readiness_reason"] == ts.RIG_MOVED_READINESS

    def test_an_unsettled_reading_does_not_restart_the_search(self, monkeypatch):
        pose = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": -2.0}
        controller, _changes = self._controller(monkeypatch, pose)
        next_id = self._move_rig(controller, pose, 1)

        pose.update(status="settling", roll_deg=-2.0)
        self._look(controller, next_id)

        assert controller.status()["status"] == "rig_moved"

    def test_the_search_restarts_every_time_the_pose_comes_back(self, monkeypatch):
        pose = {"status": "stable", "camera_pitch_deg": 0.0, "roll_deg": -2.0}
        controller, _changes = self._controller(monkeypatch, pose)
        next_id = 1
        for _ in range(3):
            next_id = self._move_rig(controller, pose, next_id)
            pose["roll_deg"] = -2.0
            self._look(controller, next_id)
            next_id += 1
            assert controller.status()["status"] == "searching"
        reasons = [item["reason"] for item in controller.status()["invalidations"]]
        assert reasons.count(ts.POSE_RETURNED_RESTART_REASON) == 3


class TestTheTapeGivesTheBallsSize:
    def test_the_tape_runs_from_the_radar_window_behind_the_lens(self):
        # 1071 mm from the radar window is 1048.7 mm from the lens in the v3 rig
        # (RX row 22.3 mm behind the lens front); the window is a physical face,
        # so the tape keeps the RX row's depth rather than the phase centre's (F11)
        expected = ts.expected_ball_diameter_px(ts.ARMS["arm5"], 1071.0, RIG)
        assert expected == pytest.approx(933.3333 * ts.BALL_DIAMETER_MM / 1048.7)
        assert ts.expected_ball_diameter_px(ts.ARMS["arm5"], None, RIG) is None

    def test_the_readout_puts_the_tape_beside_the_picture(self):
        readout = ts.ball_readout(_ball_frames(110, 230), 466.6667, 12.0)
        assert readout["found"] is True
        assert readout["expected_diameter_px"] == 12.0
        assert readout["image_only_diameter_px"] == pytest.approx(12.0, abs=1.5)
        assert "size_check" not in readout

    def test_a_tape_far_from_the_picture_names_the_suspects(self):
        readout = ts.ball_readout(_ball_frames(110, 230), 466.6667, 24.0)
        assert "check the tape" in readout.get("size_check", "")


class TestTheCameraSaysHowFar:
    def test_automatic_model_uses_active_mode_rig_offsets_and_lis3dh_pose(self):
        camera = ts._reference_ball_camera(  # pylint: disable=protected-access
            ts.ARMS["arm5"],
            RIG,
            {"camera_pitch_deg": 3.25, "roll_deg": -2.5},
            None,
            None,
        )

        assert (camera.image_width_px, camera.image_height_px) == (1280, 800)
        assert camera.ray_model.pitch_rad == pytest.approx(math.radians(3.25))
        # roll is recorded, not applied, until its sign is checked against the image
        assert camera.ray_model.roll_correction_deg == 0.0
        assert camera.camera_origin_lfu == pytest.approx((0.0, 0.0, 0.093))
        # the radar's ranges start at the IWR's phase centre, not the RX row:
        # 1.86 mm target-left, 1.38 mm further back and 7.85 mm up (audit F11)
        assert camera.radar_origin_lfu == pytest.approx((-0.001858, -0.023684, 0.050248), abs=1e-6)
        assert camera.source == "nominal_uncalibrated"
        assert camera.accuracy_qualified is False

    @pytest.mark.parametrize("reading", [{"status": "off", "error": None}, {"roll_deg": 0.5}])
    def test_a_reading_without_pitch_is_refused_not_taken_as_level(self, reading):
        # wiring audit S10: a stopped or warming LIS3DH used to leave the rig's
        # boresight pitch standing in for the measured one
        with pytest.raises(ValueError, match="pitch"):
            ts._reference_ball_camera(  # pylint: disable=protected-access
                ts.ARMS["arm5"], RIG, reading, None, None
            )

    def test_both_routes_agree_with_the_tape_on_a_level_camera(self):
        # a ball 1048.7 mm from the lens, on the floor, centred: where a level
        # 2.8 mm camera 93 mm up would see it
        focal, drop = 933.3333, 93.0 - ts.BALL_DIAMETER_MM / 2
        along = (1048.7**2 - drop**2) ** 0.5
        ball = {
            "x": 640.0,
            "y": 400.0 + focal * drop / along,
            "diameter_px": focal * ts.BALL_DIAMETER_MM / 1048.7,
        }
        cues = ts.distance_cues(ball, ts.ARMS["arm5"], 1071.0, RIG)
        assert cues["tape_mm"] == 1049
        assert cues["from_size_mm"] == pytest.approx(1048.7, abs=2)
        assert cues["from_floor_mm"] == pytest.approx(1048.7, abs=2)
        assert cues["pitch_needed_deg"] == pytest.approx(0.0, abs=0.05)

    def test_a_ball_seen_too_low_names_the_pitch_that_explains_it(self):
        ball = {"x": 640.0, "y": 522.7, "diameter_px": 32.0}
        cues = ts.distance_cues(ball, ts.ARMS["arm5"], 1121.0, RIG)
        assert cues["from_floor_off_pct"] < -40
        assert cues["from_size_off_pct"] > 10
        # seen further below the axis than it lies below the horizon: the
        # camera points up
        assert cues["pitch_needed_deg"] == pytest.approx(3.7, abs=0.2)

    def test_a_placement_is_kept_with_its_frame(self, tmp_path):
        p = params(arm_id="arm5", tee_mm=1071)
        status = {"applied": {"exposure_us": 296, "gain": 8.0}, "ball": {"found": True, "x": 1.0}}
        frame = np.full((800, 1280), 60, np.uint8)
        assert ts.record_placement(tmp_path, p, status, frame) == 1
        assert ts.record_placement(tmp_path, p, status, frame) == 2
        folder = ts.tester_root(tmp_path, "20260922-name") / "calibration"
        rows = [json.loads(line) for line in (folder / "placements.jsonl").read_text().splitlines()]
        assert [r["placement"] for r in rows] == [1, 2]
        assert rows[0]["tee_mm"] == 1071 and rows[0]["arm"]["width"] == 1280
        assert (folder / rows[1]["frame"]).stat().st_size > 1280 * 800

    def test_recording_needs_a_live_frame_but_not_a_tape(self, tmp_path):
        client, _live = TestLiveEndpoints()._client(tmp_path)
        body = {"tester_id": "20260922-name", "arm_id": "arm5", "environment": "indoors"}
        assert client.post("/api/tester/placement", json=body).status_code == 409
        listed = client.get(
            "/api/tester/placements?" + "&".join(f"{k}={v}" for k, v in body.items())
        )
        assert listed.get_json() == {"placements": []}

    def test_camera_candidate_is_persisted_unresolved_without_tape(self, tmp_path, monkeypatch):
        from openflight.camera.reference_ball_range import (
            ReferenceBallRangeCandidate,
            ReferenceBallRangeResult,
        )

        client, live = TestLiveEndpoints()._client(tmp_path)
        body = {"tester_id": "20260922-name", "arm_id": "arm5", "environment": "indoors"}
        client.post("/api/tester/live", json=body)
        assert _wait(lambda: live.recent_frames()[1] is not None)
        candidate = ReferenceBallRangeCandidate(
            x_px=640.0,
            y_px=470.0,
            diameter_px=38.0,
            area_px=1100,
            size_point_lfu_m=(0.0, 1.1, 0.02135),
            size_radar_range_m=1.101,
            floor_camera_range_m=1.073,
            size_camera_range_m=1.08,
            floor_range_uncertainty_m=0.04,
            size_range_uncertainty_m=0.09,
            range_disagreement_m=0.007,
            consistency_sigma=0.07,
            source="nominal_uncalibrated",
            confidence="experimental",
            score=0.07,
            rejection_reason=None,
        )
        searched = []

        def estimate(*_args, **kwargs):
            searched.append(kwargs)
            return ReferenceBallRangeResult(
                "selected", "experimental", candidate, (candidate,), {"capture_mode": "1280x800"}
            )

        monkeypatch.setattr(ts, "estimate_patch_ball", estimate)
        # the camera looks only inside a confirmed patch (P8-2)
        camera = ts._reference_ball_camera(  # pylint: disable=protected-access
            ts.ARMS["arm5"], RIG, {"camera_pitch_deg": 0.0, "roll_deg": 0.0}, None, None
        )
        record = ts.patch_record(
            camera,
            ts.ground_patch.patch_at(camera, 1.1),
            tilt={"camera_pitch_deg": 0.0},
            roll_deg=0.0,
            source="tester_dragged",
        )
        monkeypatch.setattr(ts, "confirmed_placement_box", lambda _root, _eligibility: record)

        response = client.post("/api/tester/placement", json=body)

        assert response.status_code == 200
        assert len(searched) == 1 and "search" in searched[0]
        assert response.get_json()["tee_range"]["status"] == "unresolved"
        state = ts.read_arm_state(tmp_path, body["tester_id"], body["arm_id"])
        assert state["tee_range_solution"]["selected_range_m"] is None
        assert state["tee_range_solution"]["candidates"][0]["source_group"] == "camera"
        row = json.loads(
            (tmp_path / body["tester_id"] / "calibration" / "placements.jsonl")
            .read_text()
            .splitlines()[0]
        )
        assert row["tee_mm"] is None
        assert row["automatic_range"]["selected"]["size_radar_range_m"] == pytest.approx(1.101)


class FakeTiltService:
    """The inclinometer service's surface, holding one still reading."""

    last_error = None

    def __init__(self, pitch_deg, x_g=0.0):
        from openflight.inclinometer.models import OrientationSnapshot

        y_g = math.sin(math.radians(pitch_deg))
        self.snapshot = OrientationSnapshot(
            timestamp=0.0,
            x_g=x_g,
            y_g=y_g,
            z_g=math.cos(math.radians(pitch_deg)),
            gravity_g=1.0,
            raw_pitch_deg=pitch_deg,
            calibrated_pitch_deg=pitch_deg,
            pitch_std_deg=0.1,
            sample_count=8,
        )
        self.running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    def snapshot_for_impact(self, _timestamp):
        from openflight.inclinometer.models import SnapshotSelection

        return SnapshotSelection(snapshot=self.snapshot, status="stable", age_s=0.1)


class TestTheInclinometerRunsBesideThePage:
    def test_its_reading_becomes_the_cameras_pitch_the_kiosks_way(self):
        tilt = ts.EnclosureTilt(RIG, service_factory=lambda: FakeTiltService(3.3, x_g=0.052))
        tilt.start()
        reading = tilt.reading()
        # v3: the camera is level in a housing expected to sit level
        assert reading["pitch_deg"] == pytest.approx(3.3)
        assert reading["expected_pitch_deg"] == 0.0
        assert reading["camera_pitch_deg"] == pytest.approx(3.3)
        assert reading["roll_deg"] == pytest.approx(math.degrees(math.atan2(0.052, 1.0)), abs=0.05)
        # the page shows which way round the rig file says the board is
        assert reading["mount_yaw_deg"] == 180.0
        assert reading["roll_calibration"]["applied"] is False

    def test_a_unit_that_verified_and_zeroed_its_roll_says_so(self, tmp_path):
        from openflight.inclinometer import orientation_check as oc  # noqa: PLC0415

        path = tmp_path / oc.FILE_NAME
        store = oc.MountStore(path, rig_yaw_deg=180.0)
        store.record_pass({"front_up_deg": 6.0})
        store.record_roll({"left_up_deg": 6.0}, verified=True)
        store.record_roll_zero(oc.reversal_roll_zero(1.0, 0.6, 1.0))
        tilt = ts.EnclosureTilt(
            RIG, service_factory=lambda: FakeTiltService(0.0, x_g=0.03), mount_path=path
        )
        tilt.start()
        reading = tilt.reading()

        assert reading["roll_calibration"]["applied"] is True
        assert reading["roll_calibration"]["zero_deg"] == pytest.approx(0.8)
        # the box pads only the residual: the camera applies the roll
        assert ts._placement_roll_deg(RIG, reading) == 0.0  # pylint: disable=protected-access

    def test_without_a_sensor_it_says_so(self):
        def broken():
            raise OSError("no I2C bus")

        tilt = ts.EnclosureTilt(RIG, service_factory=broken)
        tilt.start()
        assert tilt.reading() == {"status": "off", "error": "OSError: no I2C bus"}

    def test_the_floor_agrees_with_the_tape_once_the_measured_pitch_is_applied(self):
        # where a camera pitched 3.5 deg up, 93 mm high, sees a ball 1048.7 mm away
        focal, drop, pitch = 933.3333, 93.0 - ts.BALL_DIAMETER_MM / 2, math.radians(3.5)
        along = (1048.7**2 - drop**2) ** 0.5
        ball = {"x": 640.0, "y": 400.0 + focal * math.tan(pitch + math.atan(drop / along))}
        ball["diameter_px"] = focal * ts.BALL_DIAMETER_MM / 1048.7
        level = ts.distance_cues(ball, ts.ARMS["arm5"], 1071.0, RIG)
        measured = ts.distance_cues(ball, ts.ARMS["arm5"], 1071.0, RIG, {"camera_pitch_deg": 3.5})
        assert level["from_floor_off_pct"] < -40
        assert measured["from_floor_mm"] == pytest.approx(1048.7, abs=3)
        assert measured["pitch_unexplained_deg"] == pytest.approx(0.0, abs=0.05)
        assert measured["camera_pitch_source"] == "inclinometer"

    def test_the_swings_hand_the_sensor_to_the_kiosk_and_take_it_back(self, tmp_path):
        class Recorder(ts.TesterJobManager):
            def start(self, action, commands, log_path, on_finish=None):
                self.finish = on_finish

        fake = FakeTiltService(0.0)
        tilt = ts.EnclosureTilt(RIG, service_factory=lambda: fake)
        tilt.start()
        manager = Recorder()
        client = eligible_app(
            sessions_root=tmp_path,
            rig_geometry=RIG,
            manager=manager,
            live_view=ts.LiveView(camera_factory=FakeCamera),
            tilt=tilt,
        ).test_client()
        p = params(tee_mm=1524)
        screened(tmp_path, p)
        body = {"tester_id": "20260922-name", "arm_id": "arm1", "environment": "indoors"}
        response = client.post("/api/tester/run", json={**body, "tee_mm": 1524, "action": "swings"})
        assert response.status_code == 202
        assert fake.running is False
        range_record = json.loads(
            (
                tmp_path / "20260922-name" / "arm1" / "paired" / "run-01" / "tee_range.json"
            ).read_text(encoding="utf-8")
        )
        assert range_record["status"] == "unresolved"
        assert range_record["selected_range_m"] is None
        assert range_record["candidates"][0]["source_group"] == "manual_truth"
        arm_state = ts.read_arm_state(tmp_path, "20260922-name", "arm1")
        assert arm_state["tee_range_m"] is None
        assert arm_state["tee_range_validation_truth_m"] == pytest.approx(1.524)
        manager.finish("swings", 0)
        assert fake.running is True
        status = client.post("/api/tester/status", json=body).get_json()
        assert status["inclinometer"]["status"] == "stable"


def test_the_page_reads_a_turned_board_the_way_the_kiosk_does(monkeypatch):
    from openflight.inclinometer import MountedAccelerometer

    made = {}

    class Board:
        def __init__(self, **_kwargs):
            pass

    class Service:
        def __init__(self, sensor, **_kwargs):
            made["sensor"] = sensor

    monkeypatch.setattr("openflight.inclinometer.LIS3DH", Board)
    monkeypatch.setattr("openflight.inclinometer.InclinometerService", Service)

    ts.EnclosureTilt(RIG)._make()

    assert isinstance(made["sensor"], MountedAccelerometer)
    assert made["sensor"].yaw_deg == 180.0


class BallCamera(FakeCamera):
    """The fake camera, looking at a well-lit resting ball in the 320x200 mode."""

    def capture_request(self):
        time.sleep(0.002)
        request_ = FakeRequest(320, 200, 0)
        request_.raw[:, 1::2] = _ball_frames(110, 230, n=1)[0]
        return request_


class BallCamera640(FakeCamera):
    """The same ball in the 640x400 mode: 320x200 is refused for measurement (C12)."""

    def capture_request(self):
        time.sleep(0.002)
        request_ = FakeRequest(640, 400, 0)
        request_.raw[:, 1::2] = _ball_frames(110, 230, n=1, width=640, height=400, diameter=24.0)[0]
        return request_


class TestEachPlacementKeepsOptionalTapeSeparate:
    body = {"tester_id": "20260922-name", "arm_id": "arm4", "environment": "indoors"}

    def _client(self, tmp_path):
        live = ts.LiveView(camera_factory=BallCamera640)
        app = eligible_app(
            sessions_root=tmp_path, rig_geometry=RIG, live_view=live, tilt=_level_tilt()
        )
        return app.test_client(), live

    def test_a_new_tape_reference_needs_no_restart_and_does_not_guide_detection(self, tmp_path):
        client, live = self._client(tmp_path)
        try:
            client.post("/api/tester/live", json={**self.body, "tee_mm": 1661})
            assert _wait(lambda: live.recent_frames()[1] is not None)
            for tee in (1661, 1261):
                response = client.post("/api/tester/placement", json={**self.body, "tee_mm": tee})
                assert response.status_code == 200, response.get_json()
        finally:
            live.stop()
        query = "&".join(f"{k}={v}" for k, v in self.body.items())
        rows = client.get(f"/api/tester/placements?{query}").get_json()["placements"]
        assert [r["tee_mm"] for r in rows] == [1661, 1261]
        assert rows[0]["automatic_range"]["selected"] == rows[1]["automatic_range"]["selected"]

    def test_a_placement_for_another_arm_is_refused(self, tmp_path):
        client, live = self._client(tmp_path)
        try:
            client.post("/api/tester/live", json={**self.body, "tee_mm": 1661})
            assert _wait(lambda: live.recent_frames()[1] is not None)
            response = client.post(
                "/api/tester/placement", json={**self.body, "arm_id": "arm5", "tee_mm": 1661}
            )
        finally:
            live.stop()
        assert response.status_code == 409
        assert "another arm" in response.get_json()["error"]


class TestTheRowTheFloorPredicts:
    def test_it_follows_distance_and_tilt(self):
        # 2028.7 mm from the lens, lens 93 mm up, camera pitched 3.4 deg up
        row, band = ts.expected_ball_row_px(ts.ARMS["arm5"], 2051.0, RIG, {"camera_pitch_deg": 3.4})
        assert row == pytest.approx(488.6, abs=0.5)
        assert band == pytest.approx(90.0)

    def test_without_a_measured_tilt_the_band_is_wider(self):
        _row, band = ts.expected_ball_row_px(ts.ARMS["arm5"], 2051.0, RIG, {"status": "off"})
        assert band == pytest.approx(150.0)
        assert ts.expected_ball_row_px(ts.ARMS["arm5"], None, RIG) is None


def test_the_size_route_never_reads_the_tapes_own_size_back():
    # the picture alone found something else: the ring's size is the tape's
    ball = {"x": 748.6, "y": 505.8, "diameter_px": 19.9, "expected_diameter_px": 19.7}
    ball["image_only_diameter_px"] = None
    cues = ts.distance_cues(ball, ts.ARMS["arm5"], 2051.0, RIG)
    assert cues["from_size_mm"] is None
    assert "from_size_off_pct" not in cues


def test_no_ball_on_a_floor_clipped_white_says_to_lower_the_exposure():
    frames = np.full((5, 800, 1280), 40, dtype=np.uint8)
    frames[:, 420:, :] = 255

    ball = ts.ball_readout(frames, 933.3333, 19.7, (486.0, 90.0))

    assert ball["found"] is False
    assert "clipped white" in ball["reason"]
    assert "lower the exposure" in ball["reason"]


class TestTheLadder:
    body = {"tester_id": "20260922-name", "arm_id": "arm5", "environment": "indoors"}

    def test_the_second_mode_is_640x400_at_288(self):
        arm = ts.ARMS["arm6"]
        assert (arm.width, arm.height, arm.fps, arm.exposure_us) == (640, 400, 288.0, 300)

    def test_a_ladder_run_starts_the_kiosk_in_study_mode_without_a_tape(self, tmp_path):
        params = ts.TesterParameters("20260922-name", "arm5", "indoors")
        ts.write_arm_state(tmp_path, params, gain=3.0, gain_exposure_us=300)
        commands, _log = ts.action_commands(
            "ladder", params, tmp_path, RIG, "/dev/ttyAMA0", TESTER_SETUP
        )
        command = commands[0]
        assert "--study-mode" in command
        assert command[command.index("--setup-file") + 1].endswith(ts.SETUP_FILE)
        assert not [token for token in command if token.startswith("--iwr6843-tee")]
        assert command[command.index("--tester-config-hash") + 1] == "test-config"
        assert command[command.index("--inclinometer-address") + 1] == "0x18"
        assert command[command.index("--camera-capture-exposure-us") + 1] == "300"

    @pytest.mark.parametrize(
        "arm_id, expected",
        [("arm5", [612.0, 505.0, 34.0]), ("arm6", [306.0, 252.5, 17.0])],
    )
    def test_a_ladder_kiosk_is_told_where_the_setup_saw_the_ball(self, arm_id, expected):
        """P7-8: the kiosk judges each clip's analysis eligibility on the setup's ball, which
        the setup record's box carries in the pixels of the mode it starts at."""
        from openflight import tee_range

        camera = tee_range.TeeRangeCandidate(
            candidate_id="camera-setup-1-arm5",
            source="camera_reference_ball_size_range",
            source_group="camera",
            radar_slant_range_m=1.2,
            uncertainty_m=0.25,
            evidence={
                "result": {
                    "status": "selected",
                    "selected": {"x_px": 612.0, "y_px": 505.0, "diameter_px": 34.0},
                }
            },
        )
        solution = tee_range.TeeRangeSolution.unresolved([camera], reason="test")
        record = {
            "mode": "fixed",
            "box_px": [480, 380, 800, 620],
            "frame_size_px": [1280, 800],
            "camera_tilt": {"search_pad_deg": 1.0, "roll_pad_deg": 2.0},
        }
        common = {
            "target_line_record": None,
            "net_line": None,
            "rig_geometry": RIG,
            "image_size_px": (ts.ARMS[arm_id].width, ts.ARMS[arm_id].height),
        }

        box = ts.tester_setup_sections(solution, placement_box_record=record, **common)["box"]
        unseen = ts.tester_setup_sections(None, placement_box_record=record, **common)["box"]

        assert [*box["ball_px"], box["diameter_px"]] == expected
        assert unseen["state"] == "not_set"

    def test_the_ladder_needs_both_gain_screens_first(self, tmp_path):
        client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client()
        response = client.post("/api/tester/ladder/start", json=self.body)
        assert response.status_code == 409
        assert "gain" in response.get_json()["error"]

    def test_the_ladder_state_is_read_back(self, tmp_path):
        client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client()
        response = client.get("/api/tester/ladder", query_string=self.body)
        assert response.status_code == 200
        assert response.get_json()["ladder"]["current"] == "full-300"

    def test_polling_an_unstarted_tester_does_not_create_a_session(self, tmp_path):
        client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client()

        response = client.get(
            "/api/tester/ladder",
            query_string={**self.body, "tester_id": "partially-typed-name"},
        )

        assert response.status_code == 200
        assert response.get_json()["ladder"]["current"] == "full-300"
        assert not (tmp_path / "partially-typed-name").exists()

    def test_a_comparator_export_is_kept_in_the_package(self, tmp_path):
        import io as _io  # pylint: disable=import-outside-toplevel

        client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client()
        response = client.post(
            "/api/tester/comparator",
            data={
                "tester_id": "20260922-name",
                "file": (_io.BytesIO(b"shot,speed\n1,120\n"), "tm4.csv"),
            },
            content_type="multipart/form-data",
        )
        assert response.status_code == 200
        saved = tmp_path / "20260922-name" / "comparator" / "tm4.csv"
        assert saved.read_bytes().startswith(b"shot")

    def test_stopping_a_job_asks_first_then_ends_the_whole_group(self, monkeypatch):
        monkeypatch.setattr(ts, "KILL_GRACE_S", 0.05)
        killed, asked = [], []
        monkeypatch.setattr(
            ts.os, "killpg", lambda pgid, sig: killed.append((pgid, sig)), raising=False
        )
        manager = ts.TesterJobManager()
        manager._state["state"] = "running"  # pylint: disable=protected-access
        process = type(
            "P",
            (),
            {
                "pid": 4321,
                "terminate": lambda self: asked.append("terminate"),
                "poll": lambda self: None,
            },
        )()
        manager._process = process  # pylint: disable=protected-access
        assert manager.cancel() is True
        # the kiosk's own shutdown closes the radars and camera first
        assert asked == ["terminate"] and killed == []
        time.sleep(0.4)
        # a group still alive after the grace period is ended
        assert killed == [(4321, ts.signal.SIGTERM)]

    def test_group_cleanup_uses_the_owned_group_after_the_leader_exits(self, monkeypatch):
        killed = []
        monkeypatch.setattr(
            ts.os, "killpg", lambda pgid, sig: killed.append((pgid, sig)), raising=False
        )
        process = type("ExitedLeader", (), {"pid": 4321, "poll": lambda self: 0})()
        ts.TesterJobManager._end_group(process, process.pid)  # pylint: disable=protected-access
        assert killed == [(4321, ts.signal.SIGTERM)]

    def test_cancel_before_process_handoff_terminates_the_new_process(self, tmp_path, monkeypatch):
        constructing = threading.Event()
        release = threading.Event()
        group_cleanup = threading.Event()

        class DelayedProcess(_Forever):
            def __init__(self, *args, **kwargs):
                constructing.set()
                assert release.wait(2)
                super().__init__(*args, **kwargs)

            def kill(self):
                group_cleanup.set()
                self._released.set()

        manager = ts.TesterJobManager(popen=DelayedProcess)
        monkeypatch.setattr(ts, "KILL_GRACE_S", 0.01)

        def no_fake_group(_pid, _signal):
            raise OSError("test process has no real group")

        monkeypatch.setattr(ts.os, "killpg", no_fake_group, raising=False)
        manager.start("gain", [["calibrate"]], tmp_path / "gain.log")
        assert constructing.wait(1)
        assert manager.cancel_requested is False
        assert manager.cancel()
        release.set()
        deadline = time.monotonic() + 2
        while manager.status()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.01)
        assert manager.status()["state"] == "stopped"
        assert manager.cancel_requested is True  # a Stop, not a failure (audit T10)
        assert group_cleanup.wait(1)

    def test_log_directory_failure_finishes_the_job_as_an_error(self, tmp_path, monkeypatch):
        manager = ts.TesterJobManager()

        def fail_mkdir(*_args, **_kwargs):
            raise OSError("disk unavailable")

        monkeypatch.setattr(ts.Path, "mkdir", fail_mkdir)
        manager.start("gain", [["calibrate"]], tmp_path / "logs" / "gain.log")

        assert _wait(lambda: manager.status()["state"] != "running")
        status = manager.status()
        assert status["state"] == "error"
        assert status["returncode"] == -1
        assert "disk unavailable" in status["message"]

    def test_repeat_actions_preserve_the_previous_log(self, tmp_path):
        class Successful:
            pid = 10

            def __init__(self, command, **_kwargs):
                self.stdout = iter([f"ran {command[0]}\n"])

            def wait(self):
                return 0

        log_path = tmp_path / "gain.log"
        manager = ts.TesterJobManager(popen=Successful)
        manager.start("gain", [["first"]], log_path)
        assert _wait(lambda: manager.status()["state"] == "complete")
        manager.start("gain", [["second"]], log_path)
        assert _wait(lambda: manager.status()["state"] == "complete")

        contents = log_path.read_text(encoding="utf-8")
        assert "ran first" in contents
        assert "ran second" in contents

    def test_job_stays_running_until_its_finish_callback_returns(self, tmp_path):
        callback_started = threading.Event()
        release_callback = threading.Event()

        class Successful:
            pid = 10
            stdout = iter(())

            def __init__(self, *_args, **_kwargs):
                pass

            def wait(self):
                return 0

        def finish(_action, _returncode):
            callback_started.set()
            assert release_callback.wait(2)

        manager = ts.TesterJobManager(popen=Successful)
        manager.start("gain", [["first"]], tmp_path / "gain.log", on_finish=finish)
        assert callback_started.wait(1)
        assert manager.status()["state"] == "running"
        with pytest.raises(RuntimeError, match="already running"):
            manager.start("gain", [["second"]], tmp_path / "gain.log")
        release_callback.set()
        assert _wait(lambda: manager.status()["state"] == "complete")

    def test_finish_callback_failure_marks_the_job_as_an_error(self, tmp_path):
        class Successful:
            pid = 10
            stdout = iter(())

            def __init__(self, *_args, **_kwargs):
                pass

            def wait(self):
                return 0

        def fail_finish(_action, _returncode):
            raise OSError("gain record unavailable")

        manager = ts.TesterJobManager(popen=Successful)
        manager.start("gain", [["calibrate"]], tmp_path / "gain.log", on_finish=fail_finish)
        assert _wait(lambda: manager.status()["state"] != "running")

        status = manager.status()
        assert status["state"] == "error"
        assert status["returncode"] == -1
        assert "gain record unavailable" in status["message"]
        assert any("gain record unavailable" in line for line in status["output"])

    def test_a_stuck_gain_screen_is_stopped_by_its_timeout(self, monkeypatch, tmp_path):
        import threading as _threading  # pylint: disable=import-outside-toplevel

        monkeypatch.setitem(ts.ACTION_TIMEOUT_S, "gain", 0.2)
        released = _threading.Event()

        class Stuck:
            pid = 99

            def __init__(self, *args, **kwargs):
                del args, kwargs
                self.stdout = self

            def __iter__(self):
                released.wait(5)
                return iter(())

            def wait(self):
                return -15

            def terminate(self):
                released.set()

        def no_group(pid):
            raise OSError(f"no process group for {pid}")

        monkeypatch.setattr(ts.os, "getpgid", no_group, raising=False)
        manager = ts.TesterJobManager(popen=Stuck)
        manager.start("gain", [["calibrate"]], tmp_path / "gain.log")
        deadline = time.monotonic() + 3
        while manager.status()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        assert manager.status()["state"] == "stopped"


class _Forever:
    """A job that runs until it is stopped."""

    pid = 7

    def __init__(self, *args, **kwargs):
        del args, kwargs
        import threading as _threading  # pylint: disable=import-outside-toplevel

        self._released = _threading.Event()
        self.stdout = self

    def __iter__(self):
        self._released.wait(10)
        return iter(())

    def wait(self):
        return -15

    def poll(self):
        return -15 if self._released.is_set() else None

    def terminate(self):
        self._released.set()


class _LitKiosk:
    controls = (0, 0.0)

    def ready(self):
        return True

    def set_controls(self, exposure_us, gain, purpose="capture"):
        del purpose
        self.controls = (exposure_us, gain)
        return {"exposure_us": exposure_us, "gain": gain}

    def frames(self, count):
        return np.full((count, 800, 1280), 60, np.uint8)

    def frames_with_controls(self, count):
        exposure, gain = self.controls
        return {
            "frames": self.frames(count),
            "exposure_us": np.full(count, exposure, np.int32),
            "gain": np.full(count, gain, np.float32),
        }


def test_a_new_run_is_numbered_past_the_highest_not_the_count(tmp_path):
    # wiring audit T2: run-01 and run-03 made the next run "run-03" again
    for name in ("run-01", "run-03", "notes"):
        (tmp_path / "paired" / name).mkdir(parents=True)

    assert ts.next_run_directory(tmp_path).name == "run-04"
    assert ts.next_run_directory(tmp_path / "empty").name == "run-01"


class TestTheLadderHoldsUp:
    body = {"tester_id": "20260922-name", "arm_id": "arm5", "environment": "indoors"}

    def _client(self, tmp_path, monkeypatch):
        for arm in ("arm5", "arm6"):
            ts.write_arm_state(
                tmp_path,
                ts.TesterParameters("20260922-name", arm, "indoors"),
                gain=3.0,
                gain_exposure_us=300,
            )
        setup_saw_ball(tmp_path)
        monkeypatch.setattr(ts.study_ladder, "KioskClient", _LitKiosk)
        monkeypatch.setattr(ts, "KILL_GRACE_S", 0.05, raising=False)
        monkeypatch.setattr(
            ts.os,
            "killpg",
            lambda _pid, _signal: (_ for _ in ()).throw(OSError("test process has no real group")),
            raising=False,
        )
        manager = ts.TesterJobManager(popen=_Forever)
        app = eligible_app(sessions_root=tmp_path, rig_geometry=RIG, manager=manager)
        return app.test_client(), manager

    def test_pressing_start_again_while_the_ladder_runs_keeps_it(self, tmp_path, monkeypatch):
        client, manager = self._client(tmp_path, monkeypatch)
        try:
            assert client.post("/api/tester/ladder/start", json=self.body).status_code == 200
            again = client.post("/api/tester/ladder/start", json=self.body)
            assert again.status_code == 200
            assert manager.status()["state"] == "running"
        finally:
            manager.cancel()

    def test_the_ladder_reads_only_the_run_it_started(self, tmp_path, monkeypatch):
        old = tmp_path / "20260922-name" / "arm5" / "paired" / "run-01"
        old.mkdir(parents=True)
        client, manager = self._client(tmp_path, monkeypatch)
        try:
            client.post("/api/tester/ladder/start", json=self.body)
            status = client.get("/api/tester/ladder", query_string=self.body).get_json()
            assert status["run_dir"].endswith("run-02")
        finally:
            manager.cancel()

    def test_a_failed_ladder_start_hands_the_inclinometer_back(self, tmp_path, monkeypatch):
        # wiring audit T2: a failure between stopping the LIS3DH and starting the
        # kiosk left the page's tilt reading off for the rest of the session
        for arm in ("arm5", "arm6"):
            ts.write_arm_state(
                tmp_path,
                ts.TesterParameters("20260922-name", arm, "indoors"),
                gain=3.0,
                gain_exposure_us=300,
            )
        setup_saw_ball(tmp_path)
        monkeypatch.setattr(ts.study_ladder, "KioskClient", _LitKiosk)
        tilt = ts.EnclosureTilt(RIG, service_factory=lambda: FakeTiltService(0.0))
        tilt.start()

        def collide(*_args, **_kwargs):
            raise FileExistsError("run-02 already exists")

        monkeypatch.setattr(ts, "write_setup_admission", collide)
        manager = ts.TesterJobManager(popen=_Forever)
        app = eligible_app(sessions_root=tmp_path, rig_geometry=RIG, manager=manager, tilt=tilt)

        response = app.test_client().post("/api/tester/ladder/start", json=self.body)

        assert response.status_code == 409
        assert "already exists" in response.get_json()["error"]
        assert tilt.reading()["status"] != "off"
        assert manager.status()["state"] != "running"

    def test_stop_cancels_the_ladder_and_a_pending_mode_restart(self, tmp_path, monkeypatch):
        runners = []
        monkeypatch.setattr(
            ts.study_ladder.LadderRunner, "start", lambda runner: runners.append(runner)
        )
        client, manager = self._client(tmp_path, monkeypatch)
        waiting = threading.Event()
        release = threading.Event()
        original_status = manager.status

        def status():
            if threading.current_thread().name == "ladder-next-mode":
                waiting.set()
                assert release.wait(5)
            return original_status()

        monkeypatch.setattr(manager, "status", status)
        worker = None
        try:
            started = client.post("/api/tester/ladder/start", json=self.body).get_json()
            runner = runners[0]
            runner.state.begin("full-300", 3.0, {"ok": False, "reason": "too dark"})
            runner._on_mode_done("arm5")  # pylint: disable=protected-access
            assert waiting.wait(2)
            worker = next(t for t in threading.enumerate() if t.name == "ladder-next-mode")
            again = client.post("/api/tester/ladder/start", json=self.body)
            assert again.status_code == 200
            assert again.get_json()["run_dir"] == started["run_dir"]
            assert len(runners) == 1
            stopped = client.post("/api/tester/stop")
            assert stopped.status_code == 200
            release.set()
            worker.join(timeout=3)
            assert not worker.is_alive()
            status_data = client.get("/api/tester/ladder", query_string=self.body).get_json()
            assert status_data["run_dir"] == started["run_dir"]
            assert status_data["job"]["state"] != "running"
            assert runner.stopped
            assert runner.state.to_dict()["rungs"]["half-300"]["status"] == "pending"
        finally:
            release.set()
            if worker is not None:
                worker.join(timeout=3)
            client.post("/api/tester/stop")
            manager.cancel()

    def test_stop_then_resume_keeps_progress_and_uses_a_new_run(self, tmp_path, monkeypatch):
        runners = []
        monkeypatch.setattr(
            ts.study_ladder.LadderRunner, "start", lambda runner: runners.append(runner)
        )
        client, manager = self._client(tmp_path, monkeypatch)
        try:
            started = client.post("/api/tester/ladder/start", json=self.body).get_json()
            runner = runners[0]
            runner.state.begin("full-300", 3.0, {"ok": True})
            runner.state.record_swing({"capture": "camera_a", "color": "green", "reasons": []})
            client.post("/api/tester/stop")
            assert runner.stopped
            deadline = time.monotonic() + 2
            while manager.status()["state"] == "running" and time.monotonic() < deadline:
                time.sleep(0.01)
            manager._state["state"] = "stopped"  # pylint: disable=protected-access
            resumed = client.post("/api/tester/ladder/start", json=self.body)
            assert resumed.status_code == 200
            assert resumed.get_json()["run_dir"] != started["run_dir"]
            assert runners[1].state.accepted("full-300") == 1
            assert not runners[1].stopped
        finally:
            client.post("/api/tester/stop")
            manager.cancel()

    def test_pending_photo_resume_stays_in_full_mode_and_exposes_identity(
        self, tmp_path, monkeypatch
    ):
        runners = []
        monkeypatch.setattr(
            ts.study_ladder.LadderRunner, "start", lambda runner: runners.append(runner)
        )
        state = ts.study_ladder.LadderState(tmp_path / "20260922-name" / "ladder.json")
        state.begin("full-300", 3.0, {"ok": True})
        state.record_swing(
            {"capture": "red-first", "color": "red", "reasons": [], "light_cause": "zone_dark"}
        )
        state.record_swing({"capture": "green-middle", "color": "green", "reasons": []})
        state.record_swing(
            {"capture": "camera_final", "color": "red", "reasons": [], "light_cause": "zone_dark"}
        )
        client, manager = self._client(tmp_path, monkeypatch)
        try:
            response = client.post("/api/tester/ladder/start", json=self.body)
            data = response.get_json()
            assert response.status_code == 200
            assert "arm5" in data["run_dir"]
            assert data["pending_photo"] == {
                "capture": "camera_final",
                "rung_id": "full-300",
            }
            assert data["photo_target"] == data["pending_photo"]
            assert data["stopped"] is False
            assert runners[0].mode == "arm5"
        finally:
            client.post("/api/tester/stop")
            manager.cancel()

    def test_photo_route_rejects_stale_identity_and_skip_records_decision(
        self, tmp_path, monkeypatch
    ):
        runners = []
        monkeypatch.setattr(
            ts.study_ladder.LadderRunner, "start", lambda runner: runners.append(runner)
        )
        client, manager = self._client(tmp_path, monkeypatch)
        try:
            client.post("/api/tester/ladder/start", json=self.body)
            runner = runners[0]
            runner.state.begin("full-300", 3.0, {"ok": True})
            runner.state.record_swing(
                {"capture": "red-first", "color": "red", "reasons": [], "light_cause": "zone_dark"}
            )
            runner.state.record_swing({"capture": "green-middle", "color": "green", "reasons": []})
            runner.state.record_swing(
                {
                    "capture": "camera_final",
                    "color": "red",
                    "reasons": [],
                    "light_cause": "zone_dark",
                }
            )
            stale = client.post(
                "/api/tester/ladder/photo",
                json={
                    **self.body,
                    "capture": "camera_old",
                    "rung_id": "full-300",
                    "action": "skip",
                },
            )
            assert stale.status_code == 409
            skipped = client.post(
                "/api/tester/ladder/photo",
                json={
                    **self.body,
                    "capture": "camera_final",
                    "rung_id": "full-300",
                    "action": "skip",
                },
            )
            assert skipped.status_code == 200
            assert skipped.get_json()["pending_photo"] is None
            assert skipped.get_json()["photo_target"] is None
            assert runner.state.to_dict()["photo_skips"]["camera_final"]["rung_id"] == "full-300"
        finally:
            client.post("/api/tester/stop")
            manager.cancel()

    def test_package_waits_for_an_inflight_photo_action(self, tmp_path, monkeypatch):
        runners = []
        monkeypatch.setattr(
            ts.study_ladder.LadderRunner, "start", lambda runner: runners.append(runner)
        )
        client, manager = self._client(tmp_path, monkeypatch)
        called = threading.Event()

        def command(*_args):
            called.set()
            return [sys.executable, "-c", "pass"]

        monkeypatch.setattr(ts.review_routes, "analysis_command", command)
        held = False
        try:
            client.post("/api/tester/ladder/start", json=self.body)
            active = client.post("/api/tester/package", json=self.body)
            assert active.status_code == 409
            assert "stop" in active.get_json()["error"]
            client.post("/api/tester/stop")
            deadline = time.monotonic() + 2
            while manager.status()["state"] == "running" and time.monotonic() < deadline:
                time.sleep(0.01)
            manager._state["state"] = "stopped"  # pylint: disable=protected-access
            runner = runners[0]
            runner._lock.acquire()  # pylint: disable=protected-access
            held = True
            result = []

            def request_package():
                with client.application.test_client() as package_client:
                    response = package_client.post("/api/tester/package", json=self.body)
                    result.append((response.status_code, response.get_json()))

            worker = threading.Thread(target=request_package)
            worker.start()
            assert not called.wait(0.2)
            runner._lock.release()  # pylint: disable=protected-access
            held = False
            worker.join(3)
            assert called.is_set()
            assert result[0][0] == 202, result
        finally:
            if held:
                runner._lock.release()  # pylint: disable=protected-access
            manager.cancel()

    @pytest.mark.parametrize("restart_fails", [False, True])
    def test_mode_transition_starts_or_reports_its_failure(
        self, tmp_path, monkeypatch, restart_fails
    ):
        runners = []
        monkeypatch.setattr(
            ts.study_ladder.LadderRunner, "start", lambda runner: runners.append(runner)
        )
        client, manager = self._client(tmp_path, monkeypatch)
        completed = threading.Event()
        try:
            assert client.post("/api/tester/ladder/start", json=self.body).status_code == 200
            runner = runners[0]
            tick = runner.tick

            def tick_and_signal():
                try:
                    tick()
                finally:
                    completed.set()

            monkeypatch.setattr(runner, "tick", tick_and_signal)
            if restart_fails:
                stop = runner.stop

                def stop_and_signal(**kwargs):
                    stop(**kwargs)
                    completed.set()

                def failed_start(*args, **kwargs):
                    raise RuntimeError("camera unavailable")

                monkeypatch.setattr(runner, "stop", stop_and_signal)
                monkeypatch.setattr(manager, "start", failed_start)
            runner.state.begin("full-300", 3.0, {"ok": False, "reason": "too dark"})
            runner._on_mode_done("arm5")  # pylint: disable=protected-access
            assert completed.wait(3)
            result = client.get("/api/tester/ladder", query_string=self.body).get_json()
            if restart_fails:
                assert runner.stopped
                assert "camera unavailable" in result["last_verdict"]["reasons"][0]
                assert result["ladder"]["rungs"]["half-300"]["status"] == "pending"
            else:
                assert result["job"]["state"] == "running"
                assert "arm6" in result["run_dir"]
                assert result["ladder"]["rungs"]["half-300"]["status"] == "active"
        finally:
            client.post("/api/tester/stop")
            manager.cancel()

    def test_a_comparator_export_with_spaces_in_its_name_is_kept(self, tmp_path):
        import io as _io  # pylint: disable=import-outside-toplevel

        client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client()
        response = client.post(
            "/api/tester/comparator",
            data={
                "tester_id": "20260922-name",
                "file": (_io.BytesIO(b"shot,speed\n"), "Mevo Export (1).csv"),
            },
            content_type="multipart/form-data",
        )
        assert response.status_code == 200
        saved = response.get_json()["saved"]
        assert (tmp_path / "20260922-name" / "comparator" / saved).is_file()


FULL_RUNGS = [
    "full-300",
    "full-200",
    "full-150",
    "full-100",
    "full-75",
    "full-50",
    "full-30",
    "full-20",
    "full-10",
]
HALF_RUNGS = ["half-300", "half-150", "half-75", "half-30", "half-15"]


class TestTheTesterChoosesTheSettings:
    body = {"tester_id": "20260922-name", "arm_id": "arm5", "environment": "indoors"}

    def _client(self, tmp_path, monkeypatch, arms=("arm5", "arm6"), **screens):
        for arm in arms:
            ts.write_arm_state(
                tmp_path,
                ts.TesterParameters("20260922-name", arm, self.body["environment"]),
                gain=3.0,
                gain_exposure_us=300,
                **screens.get(arm, {}),
            )
        setup_saw_ball(tmp_path)
        monkeypatch.setattr(ts.study_ladder, "KioskClient", _LitKiosk)
        monkeypatch.setattr(ts, "KILL_GRACE_S", 0.05, raising=False)
        monkeypatch.setattr(
            ts.os,
            "killpg",
            lambda _pid, _signal: (_ for _ in ()).throw(OSError("test process has no real group")),
            raising=False,
        )
        runners = []
        monkeypatch.setattr(
            ts.study_ladder.LadderRunner, "start", lambda runner: runners.append(runner)
        )
        manager = ts.TesterJobManager(popen=_Forever)
        app = eligible_app(sessions_root=tmp_path, rig_geometry=RIG, manager=manager)
        return app.test_client(), manager, runners

    def _stop(self, client, manager):
        client.post("/api/tester/stop")
        deadline = time.monotonic() + 2
        while manager.status()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.01)
        manager._state["state"] = "stopped"  # pylint: disable=protected-access

    @pytest.mark.parametrize(
        "rungs, message",
        [([], "choose at least one setting"), (["full-300", "full-1"], "full-1"), ("all", "list")],
    )
    def test_start_refuses_an_empty_or_unknown_choice(self, tmp_path, monkeypatch, rungs, message):
        client, manager, runners = self._client(tmp_path, monkeypatch)

        response = client.post("/api/tester/ladder/start", json={**self.body, "rungs": rungs})

        assert response.status_code == 400
        assert message in response.get_json()["error"]
        assert manager.status()["state"] == "idle" and runners == []
        assert not (tmp_path / "20260922-name" / "ladder.json").exists()

    def test_only_640x400_settings_start_in_arm6_without_a_1280x800_screen(
        self, tmp_path, monkeypatch
    ):
        client, manager, runners = self._client(tmp_path, monkeypatch, arms=("arm6",))
        try:
            response = client.post(
                "/api/tester/ladder/start", json={**self.body, "rungs": HALF_RUNGS}
            )
            data = response.get_json()
            assert response.status_code == 200, data
            assert "arm6" in data["run_dir"]
            assert runners[0].mode == "arm6"
            assert data["ladder"]["current"] == "half-300"
            assert data["ladder"]["selected_rungs"] == HALF_RUNGS
            for rung_id in FULL_RUNGS:
                assert data["ladder"]["rungs"][rung_id]["reason"] == ts.study_ladder.NOT_SELECTED
            assert data["pending_photo"] is None
        finally:
            self._stop(client, manager)
            manager.cancel()

    def test_the_light_step_is_required_only_for_the_ticked_modes(self, tmp_path, monkeypatch):
        client, manager, _runners = self._client(tmp_path, monkeypatch, arms=("arm5",))
        try:
            both = client.post("/api/tester/ladder/start", json=self.body)
            assert both.status_code == 409
            assert "gain step" in both.get_json()["error"]
            half = client.post("/api/tester/ladder/start", json={**self.body, "rungs": ["half-75"]})
            assert half.status_code == 409
            assert "640×400" in half.get_json()["error"]
            full = client.post(
                "/api/tester/ladder/start", json={**self.body, "rungs": ["full-150"]}
            )
            assert full.status_code == 200, full.get_json()
            assert "arm5" in full.get_json()["run_dir"]
        finally:
            self._stop(client, manager)
            manager.cancel()

    def test_a_stale_screen_blocks_only_a_mode_with_a_ticked_setting(self, tmp_path, monkeypatch):
        self.body = {**self.body, "environment": "outdoors"}
        old = (datetime.now(timezone.utc) - timedelta(minutes=40)).isoformat()
        now = datetime.now(timezone.utc).isoformat()
        client, manager, _runners = self._client(
            tmp_path,
            monkeypatch,
            arm5={"gain_screened_at": now, "gain_environment": "outdoors"},
            arm6={"gain_screened_at": old, "gain_environment": "outdoors"},
        )
        try:
            both = client.post("/api/tester/ladder/start", json=self.body)
            assert both.status_code == 409 and both.get_json()["gain_screen_stale"] is True
            full = client.post("/api/tester/ladder/start", json={**self.body, "rungs": FULL_RUNGS})
            assert full.status_code == 200, full.get_json()
        finally:
            self._stop(client, manager)
            manager.cancel()

    def test_no_640x400_settings_end_the_ladder_without_a_mode_restart(self, tmp_path, monkeypatch):
        client, manager, runners = self._client(tmp_path, monkeypatch)
        try:
            started = client.post(
                "/api/tester/ladder/start", json={**self.body, "rungs": ["full-300"]}
            )
            assert started.status_code == 200
            runner = runners[0]
            runner.state.begin("full-300", 3.0, {"ok": False, "reason": "too dark"})
            runner._on_mode_done("arm5")  # pylint: disable=protected-access

            assert runner.stopped
            assert not any(t.name == "ladder-next-mode" for t in threading.enumerate())
            status = client.get("/api/tester/ladder", query_string=self.body).get_json()
            assert status["ladder"]["current"] is None
            assert status["run_dir"] == started.get_json()["run_dir"]
        finally:
            self._stop(client, manager)
            manager.cancel()

    def test_resuming_applies_the_new_choice_to_settings_not_yet_run(self, tmp_path, monkeypatch):
        client, manager, runners = self._client(tmp_path, monkeypatch)
        try:
            client.post("/api/tester/ladder/start", json={**self.body, "rungs": ["full-300"]})
            runners[0].state.begin("full-300", 3.0, {"ok": True})
            walking = client.post(
                "/api/tester/ladder/start", json={**self.body, "rungs": ["half-150"]}
            )
            assert walking.status_code == 200
            # a walking ladder shows where it is and ignores the choice
            assert walking.get_json()["ladder"]["selected_rungs"] == ["full-300"]
            self._stop(client, manager)

            resumed = client.post(
                "/api/tester/ladder/start", json={**self.body, "rungs": ["full-200", "half-150"]}
            )

            rungs = resumed.get_json()["ladder"]["rungs"]
            assert resumed.status_code == 200
            assert rungs["full-300"]["status"] == "active"  # never changed
            assert rungs["full-200"]["status"] == "pending"
            assert rungs["half-150"]["status"] == "pending"
            assert rungs["half-300"]["reason"] == ts.study_ladder.NOT_SELECTED
            assert "arm5" in resumed.get_json()["run_dir"]
        finally:
            self._stop(client, manager)
            manager.cancel()

    def test_a_start_without_a_choice_makes_every_setting_not_yet_run_eligible(
        self, tmp_path, monkeypatch
    ):
        state = ts.study_ladder.LadderState(tmp_path / "20260922-name" / "ladder.json")
        state.select(HALF_RUNGS)
        client, manager, runners = self._client(tmp_path, monkeypatch)
        try:
            response = client.post("/api/tester/ladder/start", json=self.body)
            data = response.get_json()
            assert response.status_code == 200
            assert data["ladder"]["current"] == "full-300"
            # without the sensor's recorded minimum, nothing under the proven 10 us runs
            unread = ts.study_ladder.rungs_below_sensor_minimum({"arm5": None, "arm6": None})
            for rung_id, entry in data["ladder"]["rungs"].items():
                expected = "skipped" if rung_id in unread else "pending"
                assert entry["status"] == expected, rung_id
            assert "arm5" in data["run_dir"] and runners[0].mode == "arm5"
        finally:
            self._stop(client, manager)
            manager.cancel()


class TestTheSensorMinimumBoundsTheLadder:
    """13 Oct: a rung shorter than the sensor reported it can go is never run."""

    body = TestTheTesterChoosesTheSettings.body
    _stop = TestTheTesterChoosesTheSettings._stop
    _client = TestTheTesterChoosesTheSettings._client

    def test_a_ticked_rung_below_the_minimum_is_left_out(self, tmp_path, monkeypatch):
        client, manager, _runners = self._client(tmp_path, monkeypatch)
        try:
            response = client.post(
                "/api/tester/ladder/start",
                json={**self.body, "rungs": ["full-10", "full-7", "full-5"]},
            )
            data = response.get_json()
            assert response.status_code == 200, data
            rungs = data["ladder"]["rungs"]
            assert rungs["full-10"]["status"] in ("pending", "active")
            assert rungs["full-7"]["status"] == "skipped"
            assert rungs["full-5"]["status"] == "skipped"
        finally:
            self._stop(client, manager)
            manager.cancel()

    def test_only_rungs_below_the_minimum_is_refused(self, tmp_path, monkeypatch):
        client, manager, runners = self._client(tmp_path, monkeypatch)

        response = client.post(
            "/api/tester/ladder/start", json={**self.body, "rungs": ["full-7", "half-3"]}
        )

        assert response.status_code == 400
        assert "sensor" in response.get_json()["error"]
        assert runners == []

    def test_pressing_a_rung_below_the_minimum_is_refused_with_why(self, tmp_path, monkeypatch):
        client, manager, runners = self._client(tmp_path, monkeypatch)

        response = client.post(
            "/api/tester/ladder/jump", json={**self.body, "rungs": ["full-5"], "rung_id": "full-5"}
        )

        assert response.status_code == 409
        assert "not been read" in response.get_json()["error"]
        assert runners == []


class TestTheTesterPressesASetting:
    """P7-13 (D12): a button per setting switches to it now, ticked or not."""

    body = TestTheTesterChoosesTheSettings.body
    _stop = TestTheTesterChoosesTheSettings._stop

    def _client(self, tmp_path, monkeypatch, arms=("arm5", "arm6"), ball_arms=("arm5",)):
        for arm in arms:
            ts.write_arm_state(
                tmp_path,
                ts.TesterParameters("20260922-name", arm, "indoors"),
                gain=3.0,
                gain_exposure_us=300,
            )
        setup_saw_ball(tmp_path, arms=ball_arms)
        monkeypatch.setattr(ts.study_ladder, "KioskClient", _LitKiosk)
        monkeypatch.setattr(ts, "KILL_GRACE_S", 0.05, raising=False)
        monkeypatch.setattr(
            ts.os,
            "killpg",
            lambda _pid, _signal: (_ for _ in ()).throw(OSError("test process has no real group")),
            raising=False,
        )
        runners = []
        monkeypatch.setattr(
            ts.study_ladder.LadderRunner, "start", lambda runner: runners.append(runner)
        )
        manager = ts.TesterJobManager(popen=_Forever)
        app = eligible_app(sessions_root=tmp_path, rig_geometry=RIG, manager=manager)
        return app.test_client(), manager, runners

    def _jump(self, client, rung_id, rungs=None):
        return client.post(
            "/api/tester/ladder/jump",
            json={**self.body, "rungs": rungs or FULL_RUNGS, "rung_id": rung_id},
        )

    def test_a_press_starts_the_ladder_directly_on_that_setting(self, tmp_path, monkeypatch):
        client, manager, runners = self._client(tmp_path, monkeypatch)
        try:
            response = self._jump(client, "half-150")  # not ticked
            data = response.get_json()
            assert response.status_code == 200, data
            assert "arm6" in data["run_dir"] and runners[0].mode == "arm6"
            assert data["ladder"]["current"] == "half-150"
            assert data["ladder"]["switches"][-1]["to"] == "half-150"
            assert data["ladder"]["switches"][-1]["kind"] == "manual"
            assert data["ladder"]["rungs"]["half-300"]["reason"] == ts.study_ladder.NOT_SELECTED
        finally:
            self._stop(client, manager)
            manager.cancel()

    @pytest.mark.parametrize("rung_id", ["full-1", None, 7])
    def test_a_press_on_an_unknown_setting_is_refused(self, tmp_path, monkeypatch, rung_id):
        client, manager, runners = self._client(tmp_path, monkeypatch)

        response = self._jump(client, rung_id)

        assert response.status_code == 400
        assert manager.status()["state"] == "idle" and runners == []

    def test_a_setting_with_its_good_swings_cannot_be_pressed(self, tmp_path, monkeypatch):
        state = ts.study_ladder.LadderState(tmp_path / "20260922-name" / "ladder.json")
        state.begin("full-300", 3.0, {"ok": True})
        for index in range(5):
            state.record_swing({"capture": f"c{index}", "color": "green", "reasons": []})
        client, manager, runners = self._client(tmp_path, monkeypatch)

        response = self._jump(client, "full-300")

        assert response.status_code == 409
        assert "full-300" in response.get_json()["error"]
        assert manager.status()["state"] == "idle" and runners == []

    def test_a_press_into_a_mode_whose_light_step_is_missing_is_refused(
        self, tmp_path, monkeypatch
    ):
        client, manager, runners = self._client(tmp_path, monkeypatch, arms=("arm5",))

        response = self._jump(client, "half-75")

        assert response.status_code == 409
        assert "gain step for both modes" in response.get_json()["error"]
        assert runners == []

    def test_a_press_into_a_mode_whose_setup_saw_no_ball_is_refused(self, tmp_path, monkeypatch):
        # 1280x800 never found the ball
        client, manager, runners = self._client(tmp_path, monkeypatch, ball_arms=("arm6",))
        try:
            refused = self._jump(client, "full-100", rungs=HALF_RUNGS)
            assert refused.status_code == 409
            assert refused.get_json()["setup_ball_missing"] is True
            assert runners == []
            started = self._jump(client, "half-150", rungs=HALF_RUNGS)
            assert started.status_code == 200, started.get_json()
            walking = self._jump(client, "full-100", rungs=HALF_RUNGS)
            assert walking.status_code == 409
            assert walking.get_json()["setup_ball_missing"] is True
            assert runners[0].state.current.rung_id == "half-150"
        finally:
            self._stop(client, manager)
            manager.cancel()

    def test_a_press_within_the_running_mode_switches_without_a_restart(
        self, tmp_path, monkeypatch
    ):
        client, manager, runners = self._client(tmp_path, monkeypatch)
        try:
            started = client.post("/api/tester/ladder/start", json=self.body).get_json()
            runners[0].state.begin("full-300", 3.0, {"ok": True})
            runners[0].state.record_swing({"capture": "c0", "color": "green", "reasons": []})

            response = self._jump(client, "full-100")

            data = response.get_json()
            assert response.status_code == 200, data
            assert data["run_dir"] == started["run_dir"]
            assert len(runners) == 1 and runners[0].mode == "arm5"
            assert manager.status()["state"] == "running"
            assert data["ladder"]["current"] == "full-100"
            assert data["ladder"]["rungs"]["full-300"]["status"] == "pending"
            assert data["ladder"]["rungs"]["full-300"]["swings"][0]["capture"] == "c0"
            saved = json.loads((tmp_path / "20260922-name" / "ladder.json").read_text("utf-8"))
            assert saved["switches"][-1]["from"] == "full-300"
            assert saved["switches"][-1]["to"] == "full-100"
        finally:
            self._stop(client, manager)
            manager.cancel()

    def test_a_press_into_the_other_mode_restarts_the_kiosk(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ts.study_ladder, "SWITCH_GRACE_S", 0.0)
        client, manager, runners = self._client(tmp_path, monkeypatch)
        try:
            started = client.post("/api/tester/ladder/start", json=self.body).get_json()
            runner = runners[0]
            response = self._jump(client, "half-150")
            assert response.status_code == 200, response.get_json()
            assert response.get_json()["ladder"]["current"] == "half-150"

            runner.tick()  # nothing in flight: the 1280x800 kiosk hands over
            worker = next(t for t in threading.enumerate() if t.name == "ladder-next-mode")
            worker.join(5)

            status = client.get("/api/tester/ladder", query_string=self.body).get_json()
            assert status["run_dir"] != started["run_dir"] and "arm6" in status["run_dir"]
            assert runner.mode == "arm6"
            assert status["ladder"]["rungs"]["half-150"]["status"] == "active"
        finally:
            self._stop(client, manager)
            manager.cancel()

    def test_a_press_while_the_ladder_changes_mode_is_refused(self, tmp_path, monkeypatch):
        client, manager, runners = self._client(tmp_path, monkeypatch)
        try:
            client.post("/api/tester/ladder/start", json=self.body)
            runners[0].mode = "between modes"

            response = self._jump(client, "full-100")

            assert response.status_code == 409
            assert "changing camera mode" in response.get_json()["error"]
        finally:
            self._stop(client, manager)
            manager.cancel()


class TestAttemptLedgerRoutes:
    def _client(self, tmp_path):
        run = tmp_path / "tester" / "arm1" / "paired" / "run-01"
        run.mkdir(parents=True)
        return eligible_app(sessions_root=tmp_path, rig_geometry=RIG).test_client(), run

    def test_saved_stopped_run_accepts_idempotent_operator_attempt(self, tmp_path):
        client, run = self._client(tmp_path)
        body = {
            "tester_id": "tester",
            "arm_id": "arm1",
            "run": "run-01",
            "request_id": "request-1",
            "entry_id": "entry-1",
            "action": "add",
            "kind": "swing",
            "operator_missed": True,
        }
        assert client.post("/api/tester/attempts", json=body).status_code == 201
        retry = client.post("/api/tester/attempts", json=body)
        assert retry.status_code == 200
        assert retry.get_json()["counts"]["physical_operator_swings"] == 1
        assert len((run / "attempt_ledger.jsonl").read_text().splitlines()) == 1

    def test_scope_listing_and_missing_ledger_are_unknown(self, tmp_path):
        client, _run = self._client(tmp_path)
        listing = client.get("/api/tester/attempts", query_string={"tester_id": "tester"})
        assert listing.get_json()["scopes"][0]["run"] == "run-01"
        state = client.get(
            "/api/tester/attempts",
            query_string={"tester_id": "tester", "arm_id": "arm1", "run": "run-01"},
        ).get_json()
        assert state["counts"]["physical_operator_swings"] is None
        assert state["reconciliation"]["status"] == "unknown"

    def test_stale_arm_scope_and_symlink_escape_are_rejected(self, tmp_path):
        client, run = self._client(tmp_path)
        wrong = client.get(
            "/api/tester/attempts",
            query_string={
                "tester_id": "tester",
                "arm_id": "arm5",
                "run_dir": str(run),
            },
        )
        assert wrong.status_code == 400
        link = tmp_path / "tester" / "arm1" / "paired" / "run-02"
        try:
            link.symlink_to(run, target_is_directory=True)
        except OSError:
            pytest.skip("directory symlinks unavailable")
        escaped = client.get(
            "/api/tester/attempts",
            query_string={"tester_id": "tester", "arm_id": "arm1", "run": "run-02"},
        )
        assert escaped.status_code == 400

    def test_duplicate_and_late_events_count_distinct_sensor_shots(self, tmp_path):
        client, run = self._client(tmp_path)
        session = run / "session_events.jsonl"
        session.write_text(
            "\n".join(
                json.dumps(event)
                for event in (
                    {"type": "shot_detected", "shot_number": 1},
                    {"type": "shot_detected", "shot_number": 1},
                    {"type": "shot", "shot_number": "1"},
                    {"type": "shot_detected", "shot_number": None},
                    {"type": "shot_detected", "shot_number": "bad"},
                )
            )
            + "\n"
        )
        body = {
            "tester_id": "tester",
            "arm_id": "arm1",
            "run": "run-01",
            "request_id": "request-1",
            "entry_id": "entry-1",
            "action": "add",
            "kind": "swing",
            "operator_missed": False,
        }
        posted = client.post("/api/tester/attempts", json=body).get_json()
        assert posted["counts"]["physical_operator_swings"] == 1
        assert posted["counts"]["logged_sensor_shots"] == 1
        with session.open("a") as handle:
            handle.write(json.dumps({"type": "shot_detected", "shot_number": 2}) + "\n")
        refreshed = client.get(
            "/api/tester/attempts",
            query_string={"tester_id": "tester", "arm_id": "arm1", "run": "run-01"},
        ).get_json()
        assert refreshed["counts"]["physical_operator_swings"] == 1
        assert refreshed["counts"]["logged_sensor_shots"] == 2
        assert refreshed["reconciliation"]["difference"] == 1


def _guided_status(
    *,
    exposure=None,
    association_status="selected",
    running=True,
    error=None,
    requested=(1250, 8.0),
    applied=(1248, 8.0),
    save_eligible=False,
):
    association = None
    if exposure is not None:
        association = {
            "status": association_status,
            "selected": {"x_px": 640.0, "y_px": 500.0, "diameter_px": 24.0}
            if association_status == "selected"
            else None,
            "save_eligible": save_eligible,
            "readiness_reason": None if save_eligible else "stabilizing",
            "static_exposure": exposure,
        }
    return {
        "running": running,
        "error": error,
        "requested": {"exposure_us": requested[0], "gain": requested[1]},
        "applied": {"exposure_us": applied[0], "gain": applied[1]},
        "association": association,
    }


def _exposure(status="searching", *, last=None, locked=False):
    return {
        "status": status,
        "stage": "refine",
        "reason": "no visible setting passed the ball-pixel gates"
        if status == "lighting_required"
        else None,
        "current_step": {"exposure_us": 1250, "gain": 8.0},
        "attempts": [{}, {}],
        "lock": {"exposure_us": 1250, "gain": 8.0, "applied_exposure_us": 1248, "applied_gain": 8.0}
        if locked
        else None,
        "last_observation": last,
        "locked_and_passing": locked,
    }


@pytest.mark.parametrize(
    ("status", "state"),
    [
        (_guided_status(running=False), "camera_unavailable"),
        (_guided_status(error="RuntimeError: boom"), "camera_error"),
        (_guided_status(), "warming"),
        (_guided_status(exposure=_exposure()), "exposure_searching"),
        (
            _guided_status(
                exposure=_exposure(last={"status": "rejected", "ball_found": False}),
                association_status="not_found",
            ),
            "looking_for_ball",
        ),
        # the loop's own end: no ball in a lit patch (P8-2)
        (_guided_status(exposure=_exposure("ball_not_found")), "ball_not_found"),
        (
            _guided_status(
                exposure=_exposure(
                    last={"status": "rejected", "ball_found": True, "failed_gates": ["clipped"]}
                )
            ),
            "optical_gates_failed",
        ),
        (_guided_status(exposure=_exposure("lighting_required")), "lighting_required"),
        (_guided_status(exposure=_exposure("ball_not_identified")), "ball_not_identified"),
        (_guided_status(exposure=_exposure("locked", locked=True)), "exposure_locked"),
    ],
)
def test_guided_camera_display_derives_one_state_per_situation(status, state):
    display = ts.guided_camera_display(status)

    assert display["state"] == state
    assert display["save_ready"] is False


def test_guided_camera_display_is_save_ready_only_on_a_held_lock():
    display = ts.guided_camera_display(
        _guided_status(exposure=_exposure("locked", locked=True), save_eligible=True)
    )

    assert display["state"] == "exposure_locked"
    assert display["save_ready"] is True
    assert display["exposure"]["lock"]["applied_exposure_us"] == 1248
    assert display["ball_outline"] == {"x_px": 640.0, "y_px": 500.0, "diameter_px": 24.0}


def test_guided_camera_display_reports_controls_that_were_not_applied():
    display = ts.guided_camera_display(
        _guided_status(exposure=_exposure(), requested=(1250, 8.0), applied=(298, 12.0))
    )

    assert display["controls"]["match"] is False
    assert display["controls"]["applied"] == {"exposure_us": 298, "gain": 12.0}


def test_guided_camera_display_draws_no_outline_without_a_real_detection():
    display = ts.guided_camera_display(
        _guided_status(
            exposure=_exposure(last={"status": "rejected", "ball_found": False}),
            association_status="not_found",
        )
    )

    assert display["ball_outline"] is None


def test_the_ladder_gets_the_gain_screens_light_equivalent_gain(tmp_path):
    # 29 Sept audit: gain_facts dropped gain_at_300_equivalent, so in sun the ladder
    # started every rung from the saved unity gain and short rungs got up to gain 10
    params = ts.TesterParameters("sun", "arm5", "outdoors")
    ts.write_arm_state(
        tmp_path,
        params,
        gain=1.0,
        gain_exposure_us=300,
        too_bright=True,
        gain_at_300_equivalent=0.45,
    )

    facts = ts.ladder_gain_facts(tmp_path, params)

    assert facts["gain"] == 1.0
    assert facts["gain_at_300_equivalent"] == 0.45
    assert facts["too_bright"] is True


def test_the_saved_gain_stands_in_when_no_equivalent_was_recorded(tmp_path):
    params = ts.TesterParameters("indoor", "arm5", "indoors")
    ts.write_arm_state(tmp_path, params, gain=6.0, gain_exposure_us=300)

    facts = ts.ladder_gain_facts(tmp_path, params)

    assert facts["gain_at_300_equivalent"] == 6.0


def test_the_ladder_expects_the_ball_the_setup_saw():
    from openflight import tee_range

    selected = {"x_px": 612.0, "y_px": 505.0, "diameter_px": 34.0}
    camera = tee_range.TeeRangeCandidate(
        candidate_id="camera-setup-1-arm5",
        source="camera_reference_ball_size_range",
        source_group="camera",
        radar_slant_range_m=1.2,
        uncertainty_m=0.25,
        evidence={"result": {"status": "selected", "selected": selected}},
    )
    solution = tee_range.TeeRangeSolution.unresolved([camera], reason="test")

    arm5 = ts.expected_ladder_ball(solution, "arm5")
    arm6 = ts.expected_ladder_ball(solution, "arm6")

    assert arm5 == {"x": 612.0, "y": 505.0, "diameter_px": 34.0}
    assert arm6 == {"x": 306.0, "y": 252.5, "diameter_px": 17.0}
    assert ts.expected_ladder_ball(None, "arm5") is None


def _camera_lock_candidate(mode, lock, status="selected"):
    from openflight import tee_range

    return tee_range.TeeRangeCandidate(
        candidate_id=f"camera-setup-1-{mode}",
        source="camera_reference_ball_size_range",
        source_group="camera",
        radar_slant_range_m=1.2,
        uncertainty_m=0.25,
        evidence={
            "result": {
                "status": status,
                "selected": {"x_px": 612.0, "y_px": 505.0, "diameter_px": 34.0},
            },
            "static_exposure_lock": lock,
        },
    )


# Outdoors-test-7's lock: 10 us requested, 7 applied, at unity gain
SUN_LOCK = {"exposure_us": 10, "gain": 1.0, "applied_exposure_us": 7, "applied_gain": 1.0}
SUN_FACTS = {"arm5": {"gain_at_300_equivalent": 0.547}, "arm6": {"gain_at_300_equivalent": 0.229}}


def test_each_mode_starts_from_its_own_setup_lock_applied_controls():
    """P7-12: exposure x gain as applied, not as requested."""
    from openflight import tee_range

    solution = tee_range.TeeRangeSolution.unresolved(
        [
            _camera_lock_candidate("arm5", SUN_LOCK),
            _camera_lock_candidate(
                "arm6", {**SUN_LOCK, "applied_exposure_us": 9, "applied_gain": 2.0}
            ),
        ],
        reason="test",
    )

    arm5 = ts.ladder_gain_basis(solution, "arm5", SUN_FACTS)
    arm6 = ts.ladder_gain_basis(solution, "arm6", SUN_FACTS)

    assert arm5["source"] == "setup_lock" and arm5["signal_us"] == pytest.approx(7.0)
    assert arm5["lock"] == {"arm_id": "arm5", "exposure_us": 7.0, "gain": 1.0}
    assert arm6["source"] == "setup_lock" and arm6["signal_us"] == pytest.approx(18.0)


def test_640x400_without_a_lock_scales_the_1280x800_lock_by_the_measured_mode_factor():
    """13 Oct: 640x400 gives 2.00x the 1280x800 signal per pixel (paired gain screens),
    so the scaled lock no longer depends on two gain screens being current."""
    from openflight import tee_range

    solution = tee_range.TeeRangeSolution.unresolved(
        [_camera_lock_candidate("arm5", SUN_LOCK)], reason="test"
    )

    arm6 = ts.ladder_gain_basis(solution, "arm6", SUN_FACTS)

    assert arm6["source"] == "setup_lock_scaled"
    assert arm6["mode_signal_factor"] == pytest.approx(2.0)
    assert arm6["signal_us"] == pytest.approx(7.0 / 2.0)
    assert arm6["lock"]["arm_id"] == "arm5"
    # the gain screens are not needed to scale it
    assert ts.ladder_gain_basis(solution, "arm6", {}) == arm6


@pytest.mark.parametrize(
    "lock, status",
    [
        (None, "selected"),
        ({"applied_exposure_us": 0, "applied_gain": 1.0}, "selected"),
        ({"applied_exposure_us": 7, "applied_gain": "x"}, "selected"),
        (SUN_LOCK, "ambiguous"),
    ],
)
def test_no_usable_lock_keeps_the_gain_screen_rule(lock, status):
    from openflight import tee_range

    solution = tee_range.TeeRangeSolution.unresolved(
        [_camera_lock_candidate("arm5", lock, status)], reason="test"
    )

    assert ts.ladder_gain_basis(solution, "arm5", SUN_FACTS) is None
    assert ts.ladder_gain_basis(solution, "arm6", SUN_FACTS) is None
    assert ts.ladder_gain_basis(None, "arm5", SUN_FACTS) is None


@pytest.mark.parametrize(
    "result",
    [
        {"status": "no_consistent_candidate", "selected": None},
        {"status": "ambiguous", "selected": {"x_px": 612.0, "y_px": 505.0, "diameter_px": 34.0}},
        {"status": "not_found", "selected": None},
        {"selected": {"x_px": 612.0, "y_px": 505.0, "diameter_px": 34.0}},
        {"status": "selected", "selected": {"x_px": 612.0, "y_px": 505.0, "diameter_px": 0.0}},
    ],
)
def test_only_a_camera_association_that_selected_the_ball_is_the_setups_ball(result):
    """P6-2: a withheld, ambiguous or never-selected association is no position."""
    from openflight import tee_range

    camera = tee_range.TeeRangeCandidate(
        candidate_id="camera-setup-1-arm5",
        source="camera_reference_ball_size_range",
        source_group="camera",
        radar_slant_range_m=None,
        uncertainty_m=None,
        selectable=False,
        evidence={"result": result},
    )
    solution = tee_range.TeeRangeSolution.unresolved([camera], reason="test")

    assert ts.expected_ladder_ball(solution, "arm5") is None
    assert ts.expected_ladder_ball(solution, "arm6") is None


class TestTheLadderNeedsTheSetupsBall:
    """P6-2 (D8): C refuses a ladder whose setup camera never found the ball."""

    body = {"tester_id": "20260922-name", "arm_id": "arm5", "environment": "indoors"}

    def _client(self, tmp_path, monkeypatch):
        for arm in ("arm5", "arm6"):
            ts.write_arm_state(
                tmp_path,
                ts.TesterParameters("20260922-name", arm, "indoors"),
                gain=3.0,
                gain_exposure_us=300,
            )
        monkeypatch.setattr(ts.study_ladder, "KioskClient", _LitKiosk)
        monkeypatch.setattr(ts, "KILL_GRACE_S", 0.05, raising=False)
        monkeypatch.setattr(
            ts.os,
            "killpg",
            lambda _pid, _signal: (_ for _ in ()).throw(OSError("test process has no real group")),
            raising=False,
        )
        runners = []
        monkeypatch.setattr(
            ts.study_ladder.LadderRunner, "start", lambda runner: runners.append(runner)
        )
        manager = ts.TesterJobManager(popen=_Forever)
        app = eligible_app(sessions_root=tmp_path, rig_geometry=RIG, manager=manager)
        return app.test_client(), manager, runners

    @staticmethod
    def _runs(tmp_path):
        return sorted((tmp_path / "20260922-name").glob("arm*/paired/run-*"))

    def _assert_refused(self, response, manager, tmp_path):
        assert response.status_code == 409
        data = response.get_json()
        assert data["setup_ball_missing"] is True
        assert "camera hasn't found the ball" in data["error"]
        for words in ("drag the box", "put the ball inside it", "spare balls"):
            assert words in data["error"]
        assert manager.status()["state"] == "idle"
        assert self._runs(tmp_path) == []

    @pytest.mark.parametrize("setup", ["none", "no_consistent_candidate", "ambiguous"])
    def test_c_is_refused_when_the_setups_camera_never_found_the_ball(
        self, tmp_path, monkeypatch, setup
    ):
        client, manager, runners = self._client(tmp_path, monkeypatch)
        if setup != "none":
            setup_saw_ball(tmp_path, status=setup)

        response = client.post("/api/tester/ladder/start", json=self.body)

        self._assert_refused(response, manager, tmp_path)
        assert runners == []

    def test_an_unresolved_radar_range_does_not_stop_a_ladder_whose_camera_found_the_ball(
        self, tmp_path, monkeypatch
    ):
        client, manager, runners = self._client(tmp_path, monkeypatch)
        setup_saw_ball(tmp_path)
        try:
            response = client.post("/api/tester/ladder/start", json=self.body)
            assert response.status_code == 200, response.get_json()
            assert runners[0].mode == "arm5"
        finally:
            client.post("/api/tester/stop")
            manager.cancel()

    def test_the_mode_of_the_first_setting_still_to_run_decides(self, tmp_path, monkeypatch):
        client, manager, _runners = self._client(tmp_path, monkeypatch)
        setup_saw_ball(tmp_path, arms=("arm6",))
        try:
            everything = client.post("/api/tester/ladder/start", json=self.body)
            self._assert_refused(everything, manager, tmp_path)
            half = client.post(
                "/api/tester/ladder/start",
                json={**self.body, "rungs": ["half-300", "half-150", "half-75"]},
            )
            assert half.status_code == 200, half.get_json()
            assert "arm6" in half.get_json()["run_dir"]
        finally:
            client.post("/api/tester/stop")
            manager.cancel()

    def test_resuming_is_refused_once_the_setup_has_no_ball(self, tmp_path, monkeypatch):
        client, manager, runners = self._client(tmp_path, monkeypatch)
        setup_saw_ball(tmp_path)
        try:
            assert client.post("/api/tester/ladder/start", json=self.body).status_code == 200
            runners[0].state.begin("full-300", 3.0, {"ok": True})
            client.post("/api/tester/stop")
            deadline = time.monotonic() + 2
            while manager.status()["state"] == "running" and time.monotonic() < deadline:
                time.sleep(0.01)
            manager._state["state"] = "stopped"  # pylint: disable=protected-access
            (tmp_path / "20260922-name" / "calibration" / "tee-range" / "current.json").unlink()

            resumed = client.post("/api/tester/ladder/start", json=self.body)

            assert resumed.status_code == 409
            assert resumed.get_json()["setup_ball_missing"] is True
            assert len(runners) == 1
        finally:
            client.post("/api/tester/stop")
            manager.cancel()


# Outdoors-test-3 (29 Sept), 1280x800 gain screen at 300 us: the hitting zone's
# median stayed unclipped while a sunlit patio beyond the mat clipped.
OUTDOOR_SCREEN = [
    {
        "gain": g,
        "exposure_us": 300,
        "metadata_exposure_us": 298,
        "metadata_gain": g,
        "mean": m,
        "clipped_pct": c,
        "zone_median": zm,
        "zone_clipped_pct": zc,
    }
    for g, m, c, zm, zc in (
        (1.0, 149.5, 34.2, 71.0, 23.1),
        (2.0, 183.7, 50.0, 128.0, 30.7),
        (4.0, 218.1, 60.5, 227.0, 42.9),
        (6.0, 240.6, 75.1, 255.0, 79.0),
        (12.0, 254.7, 99.1, 255.0, 99.6),
    )
]


def test_a_sun_patch_in_the_shade_is_mixed_light_not_a_request_for_gain_12():
    # audit B4: shaded mat at 71 DN with a sun patch that clips from gain 2
    results = [
        {
            "gain": 1.0,
            "mean": 90.0,
            "clipped_pct": 5.0,
            "zone_median": 71.0,
            "zone_clipped_pct": 3.0,
        },
        {
            "gain": 2.0,
            "mean": 150.0,
            "clipped_pct": 20.0,
            "zone_median": 142.0,
            "zone_clipped_pct": 12.0,
        },
        {
            "gain": 4.0,
            "mean": 230.0,
            "clipped_pct": 70.0,
            "zone_median": 250.0,
            "zone_clipped_pct": 60.0,
        },
    ]

    choice = ts.choose_gain(results)

    assert choice["gain"] == 1.0
    assert choice["mixed_light"] is True
    assert choice["lighting_required"] is False
    assert choice["too_bright"] is False


def test_the_outdoor_screen_is_too_bright_and_never_asks_for_more_gain():
    choice = ts.choose_gain(OUTDOOR_SCREEN)

    assert choice["too_bright"] is True
    assert choice["gain"] == 1.0
    assert choice["gain_at_300_equivalent"] <= 1.0


def test_a_clipped_zone_with_a_dark_median_still_asks_for_less_gain():
    results = [
        {
            "gain": 1.0,
            "mean": 90.0,
            "clipped_pct": 9.0,
            "zone_median": 71.0,
            "zone_clipped_pct": 8.0,
        }
    ]

    choice = ts.choose_gain(results)

    assert choice["too_bright"] is True
    assert choice["gain_at_300_equivalent"] <= 1.0


def test_a_dim_scene_unclipped_at_every_gain_needs_light():
    results = [
        {
            "gain": g,
            "mean": 5.0 * g,
            "clipped_pct": 0.0,
            "zone_median": 5.0 * g,
            "zone_clipped_pct": 0.0,
        }
        for g in (1.0, 2.0, 4.0, 8.0, 12.0)
    ]

    choice = ts.choose_gain(results)

    assert choice["lighting_required"] is True
    assert choice["gain"] == 12.0
    assert choice["mixed_light"] is False


def test_the_outdoor_light_index_comes_from_the_zone_median_above_black():
    light = ts.light_index([{**row, "metadata_black_level_dn": 16.0} for row in OUTDOOR_SCREEN])

    assert light["light_index"] == pytest.approx((71.0 - 16.0) / 298.0, rel=0.05)
    assert light["black_floor_dn"] == pytest.approx(16.0)
    assert light["black_floor_source"] == "sensor_metadata"


def test_a_zoned_screen_without_a_recorded_black_level_uses_the_sensors():
    light = ts.light_index(OUTDOOR_SCREEN)

    assert light["black_floor_dn"] == pytest.approx(16.0)
    assert light["black_floor_source"] == "sensor_default"
    assert light["light_index"] is not None


class _CapturingRadar:
    """A setup radar capture in flight: it owns the radar until it finishes."""

    def __init__(self):
        self.releases = 0

    def status(self):
        return {"state": "running", "action": "tee_range", "message": "capturing"}

    def release(self):
        self.releases += 1
        raise RuntimeError("the radar setup capture owns the hardware")

    def cancel(self):
        return False


class TestOwnershipBeforeSideEffects:
    """Wiring audit T11: a refused start leaves no run folder, admission or arm write."""

    body = {"tester_id": "20260922-name", "arm_id": "arm5", "environment": "indoors"}

    def _runs(self, root):
        return sorted(p.name for p in (root / "20260922-name").glob("arm*/paired/run-*"))

    def test_a_swing_start_refused_by_a_running_job_leaves_no_run_folder(self, tmp_path):
        class BusyManager(ts.TesterJobManager):
            def status(self):
                return {"state": "running", "action": "gain", "message": "busy", "output": []}

            def start(self, action, commands, log_path, on_finish=None, **_kwargs):
                raise RuntimeError("another action is already running")

        p = ts.TesterParameters("20260922-name", "arm5", "indoors")
        screened(tmp_path, p)
        before = ts.read_arm_state(tmp_path, p.tester_id, p.arm_id)
        client = eligible_app(
            sessions_root=tmp_path, rig_geometry=RIG, manager=BusyManager()
        ).test_client()

        response = client.post("/api/tester/run", json={**self.body, "action": "swings"})

        assert response.status_code == 409
        assert "owns the hardware" in response.get_json()["error"]
        assert self._runs(tmp_path) == []
        assert ts.read_arm_state(tmp_path, p.tester_id, p.arm_id) == before

    def test_a_setup_radar_capture_refuses_a_job_before_anything_is_written(self, tmp_path):
        p = ts.TesterParameters("20260922-name", "arm5", "indoors")
        screened(tmp_path, p)
        before = ts.read_arm_state(tmp_path, p.tester_id, p.arm_id)
        manager = ts.TesterJobManager(popen=_Forever)
        radar = _CapturingRadar()
        client = eligible_app(
            sessions_root=tmp_path, rig_geometry=RIG, manager=manager, static_radar=radar
        ).test_client()

        response = client.post("/api/tester/run", json={**self.body, "action": "swings"})

        assert response.status_code == 409
        assert self._runs(tmp_path) == []
        assert ts.read_arm_state(tmp_path, p.tester_id, p.arm_id) == before
        assert manager.status()["state"] == "idle"

    def test_a_ladder_start_refused_by_the_radar_leaves_no_run_folder(self, tmp_path, monkeypatch):
        for arm in ("arm5", "arm6"):
            screened(tmp_path, ts.TesterParameters("20260922-name", arm, "indoors"), gain=3.0)
        setup_saw_ball(tmp_path)
        monkeypatch.setattr(ts.study_ladder, "KioskClient", _LitKiosk)
        manager = ts.TesterJobManager(popen=_Forever)
        client = eligible_app(
            sessions_root=tmp_path,
            rig_geometry=RIG,
            manager=manager,
            static_radar=_CapturingRadar(),
        ).test_client()

        response = client.post("/api/tester/ladder/start", json=self.body)

        assert response.status_code == 409
        assert "setup_ball_missing" not in response.get_json()
        assert self._runs(tmp_path) == []
        assert manager.status()["state"] == "idle"

    def test_a_job_that_refuses_after_the_checks_takes_its_run_folder_back(self, tmp_path):
        class LateRefusal(ts.TesterJobManager):
            def start(self, action, commands, log_path, on_finish=None, **_kwargs):
                raise RuntimeError("another action is already running")

        p = ts.TesterParameters("20260922-name", "arm5", "indoors")
        screened(tmp_path, p)
        client = eligible_app(
            sessions_root=tmp_path, rig_geometry=RIG, manager=LateRefusal()
        ).test_client()

        response = client.post("/api/tester/run", json={**self.body, "action": "swings"})

        assert response.status_code == 409
        assert self._runs(tmp_path) == []

    def test_the_live_view_waits_for_a_setup_radar_capture(self, tmp_path):
        client = eligible_app(
            sessions_root=tmp_path,
            rig_geometry=RIG,
            manager=ts.TesterJobManager(popen=_Forever),
            static_radar=_CapturingRadar(),
            live_view=_NeverStartedLive(),
        ).test_client()

        response = client.post("/api/tester/live", json={**self.body, "exposure_us": 300})

        assert response.status_code == 409
        assert "owns the hardware" in response.get_json()["error"]


class _NeverStartedLive:
    running = False

    def start(self, *_args, **_kwargs):
        raise AssertionError("the live view must not start while the radar setup runs")

    def stop(self):
        return None

    def snapshot(self):
        return None, {"running": False}


# Wiring audit T14 with decision D5: a gain screen is stale after 30 minutes
# outdoors, or on another day indoors, and the tester is asked for a new one.
# local noon, so "earlier the same day" and "yesterday" hold in any time zone
NOW = datetime(2026, 9, 29, 12, 0).astimezone()


def _screened_at(tmp_path, environment, minutes_ago, screened_in=None):
    params = ts.TesterParameters("d5", "arm5", environment)
    ts.write_arm_state(
        tmp_path,
        params,
        gain=2.0,
        gain_exposure_us=300,
        gain_screened_at=(NOW - timedelta(minutes=minutes_ago)).isoformat(),
        gain_environment=screened_in or environment,
    )
    state = ts.read_arm_state(tmp_path, "d5", "arm5")
    return ts.gain_screen_age(state, ts.arm_directory(tmp_path, params), environment, now=NOW)


@pytest.mark.parametrize(
    ("environment", "minutes_ago", "stale"),
    [
        ("outdoors", 29, False),
        ("outdoors", 31, True),
        ("indoors", 8 * 60, False),  # earlier the same day
        ("indoors", 24 * 60, True),  # yesterday
    ],
)
def test_a_gain_screen_goes_stale_by_the_light_it_was_measured_in(
    tmp_path, environment, minutes_ago, stale
):
    screen = _screened_at(tmp_path, environment, minutes_ago)
    assert screen["age_s"] == pytest.approx(minutes_ago * 60)
    assert screen["environment"] == environment
    assert screen["stale"] is stale
    assert (screen["prompt"] is not None) is stale


def test_a_screen_measured_indoors_is_stale_outdoors(tmp_path):
    screen = _screened_at(tmp_path, "outdoors", 2, screened_in="indoors")
    assert screen["stale"] is True
    assert "indoors" in screen["prompt"]


def test_a_screen_with_no_recorded_time_has_no_age(tmp_path):
    params = ts.TesterParameters("d5", "arm5", "outdoors")
    ts.write_arm_state(tmp_path, params, gain=2.0, gain_exposure_us=300)
    state = ts.read_arm_state(tmp_path, "d5", "arm5")
    screen = ts.gain_screen_age(state, ts.arm_directory(tmp_path, params), "outdoors", now=NOW)
    assert screen["age_s"] is None and screen["stale"] is False


def test_an_older_screen_is_dated_by_its_folder(tmp_path):
    params = ts.TesterParameters("d5", "arm5", "outdoors")
    ts.write_arm_state(tmp_path, params, gain=2.0, gain_exposure_us=300)
    local = (NOW - timedelta(hours=2)).astimezone()
    folder = ts.arm_directory(tmp_path, params) / "gain" / local.strftime("%Y%m%d_%H%M%S")
    folder.mkdir(parents=True)
    (folder / "results.json").write_text("[]", encoding="utf-8")
    state = ts.read_arm_state(tmp_path, "d5", "arm5")
    screen = ts.gain_screen_age(state, ts.arm_directory(tmp_path, params), "outdoors", now=NOW)
    assert screen["age_s"] == pytest.approx(2 * 3600, abs=1)
    assert screen["stale"] is True


def test_the_ladder_facts_and_the_page_carry_the_screens_age(tmp_path):
    params = ts.TesterParameters("d5", "arm5", "outdoors")
    ts.write_arm_state(
        tmp_path,
        params,
        gain=1.0,
        gain_exposure_us=300,
        gain_screened_at=datetime.now(timezone.utc).isoformat(),
        gain_environment="outdoors",
    )
    facts = ts.ladder_gain_facts(tmp_path, params)
    assert facts["screen"]["stale"] is False
    assert facts["screen"]["environment"] == "outdoors"
    overview = ts.study_overview(tmp_path, "d5", environment="outdoors")
    arm5 = next(arm for arm in overview["arms"] if arm["arm_id"] == "arm5")
    assert arm5["gain_screen"]["age_s"] < 60


def test_a_failed_solve_clears_the_earlier_ball_diameter(tmp_path):
    run = tmp_path / "gain" / "20260922_120000"
    run.mkdir(parents=True)
    (run / "results.json").write_text("[]")
    with (run / "exp0300_gain6_median.pgm").open("wb") as handle:
        handle.write(b"P5\n320 200\n255\n" + bytes(320 * 200))
    solved = ts.solved_range(tmp_path, ts.ARMS["arm1"], {"gain": 6.0}, RIG)
    assert "solved_ball_diameter_px" in solved and solved["solved_ball_diameter_px"] is None
    missing = ts.solved_range(tmp_path / "none", ts.ARMS["arm1"], {"gain": 6.0}, RIG)
    assert missing["solved_ball_diameter_px"] is None


def test_the_live_view_accepts_the_setup_searchs_shortest_exposure():
    assert ts.LIVE_EXPOSURE_RANGE_US[0] == 10


def test_a_stale_gain_screen_is_measured_again_before_the_ladder(tmp_path, monkeypatch):
    """D5: 40 minutes after an outdoor screen, the ladder asks for a new one."""
    old = (datetime.now(timezone.utc) - timedelta(minutes=40)).isoformat()
    for arm in ("arm5", "arm6"):
        ts.write_arm_state(
            tmp_path,
            ts.TesterParameters("20260922-name", arm, "outdoors"),
            gain=1.0,
            gain_exposure_us=300,
            gain_screened_at=old,
            gain_environment="outdoors",
        )
    monkeypatch.setattr(ts.study_ladder, "KioskClient", _LitKiosk)
    manager = ts.TesterJobManager(popen=_Forever)
    client = eligible_app(sessions_root=tmp_path, rig_geometry=RIG, manager=manager).test_client()

    response = client.post(
        "/api/tester/ladder/start",
        json={"tester_id": "20260922-name", "arm_id": "arm5", "environment": "outdoors"},
    )

    assert response.status_code == 409
    body = response.get_json()
    assert body["gain_screen_stale"] is True
    assert "Measure the light again" in body["error"] and "40 min old" in body["error"]
    assert manager.status()["state"] == "idle"


def test_a_stored_pre_s11_candidate_still_matches_a_new_one():
    """Wiring audit S11: evidence saved under floor_radar_range_m is still read."""
    base = {"x_px": 640.0, "y_px": 500.0, "diameter_px": 30.0, "floor_range_uncertainty_m": 0.02}
    old = {**base, "floor_radar_range_m": 1.50}
    new = {**base, "size_radar_range_m": 1.51}
    assert ts._same_guided_candidate(old, new) is True
    assert ts._same_guided_candidate(old, {**new, "size_radar_range_m": 1.9}) is False
