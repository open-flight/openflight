"""The ready light: one readiness state from what the sensors report."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from openflight.ready_light import IWR_TYPICAL_DUMP_S, ReadyLight, SensorStates, compute_state

NOW = 1_790_800_000.0


def _ops(phase="armed", since=NOW - 5.0, **overrides):
    return {"running": True, "serial_open": True, "phase": phase, "phase_since": since, **overrides}


def _iwr(**overrides):
    return {
        "running": True,
        "armed": True,
        "worker_alive": True,
        "serial_open": True,
        "dumping": False,
        "queued": False,
        "dump_started_at": None,
        "typical_dump_s": IWR_TYPICAL_DUMP_S,
        **overrides,
    }


def _camera(**overrides):
    return {
        "running": True,
        "latest_frame_age_s": 0.01,
        "requested_size": [1280, 800],
        "resolved_size": [1280, 800],
        "controls_purpose": "capture",
        "collecting_tail": False,
        "awaiting_handoff": False,
        "saving": False,
        "pending_saves": 0,
        "clip_started_at": None,
        "typical_clip_s": None,
        "buffered_frames": 24,
        "required_pre_frames": 24,
        "fps": 120.0,
        **overrides,
    }


def _states(**overrides):
    values = {"ops": _ops(), "iwr": _iwr(), "camera": _camera()}
    values.update(overrides)
    return SensorStates(**values)


@pytest.mark.parametrize("fitted", [True, False], ids=["all fitted", "OPS only"])
def test_green_only_when_every_fitted_sensor_is_ready(fitted):
    states = _states() if fitted else SensorStates(ops=_ops(), iwr=None, camera=None)
    light = compute_state(states, NOW)

    assert (light["state"], light["word"], light["time_left_s"]) == ("green", "SWING", None)


@pytest.mark.parametrize(
    ("phase", "cause"),
    [
        ("dumping", "OPS243 dumping"),
        ("draining", "OPS243 draining"),
        ("rearming", "OPS243 re-arming"),
        ("rearmed", "OPS243 processing the shot"),
    ],
)
def test_ops_busy_phases_are_amber_with_a_rough_time_left(phase, cause):
    light = compute_state(_states(ops=_ops(phase, since=NOW - 0.2)), NOW)

    assert light["state"] == "amber"
    assert light["word"] == "WAIT"
    assert light["cause"] == cause
    assert light["time_left_s"] is not None and light["time_left_s"] >= 0


@pytest.mark.parametrize(
    ("iwr", "time_left_s"),
    [
        (_iwr(dumping=True, dump_started_at=NOW - 2.0), IWR_TYPICAL_DUMP_S - 2.0),
        (_iwr(queued=True), IWR_TYPICAL_DUMP_S),  # an edge queued for the IWR is already a dump
        (_iwr(dumping=True, dump_started_at=NOW - 30.0), 0.0),  # an overrun is never negative
    ],
)
def test_iwr_dump_is_amber_with_its_typical_time_left(iwr, time_left_s):
    light = compute_state(_states(iwr=iwr), NOW)

    assert (light["state"], light["cause"]) == ("amber", "IWR6843 dumping")
    assert light["time_left_s"] == pytest.approx(time_left_s)


@pytest.mark.parametrize(
    "camera",
    [
        _camera(collecting_tail=True),
        _camera(awaiting_handoff=True),
        _camera(saving=True),
        _camera(pending_saves=1),
    ],
)
def test_camera_saving_a_clip_is_amber(camera):
    light = compute_state(_states(camera=camera), NOW)

    assert light["state"] == "amber"
    assert light["cause"] == "camera saving a clip"


def test_camera_save_time_left_comes_from_the_last_clip():
    camera = _camera(saving=True, clip_started_at=NOW - 1.0, typical_clip_s=3.0)

    assert compute_state(_states(camera=camera), NOW)["time_left_s"] == pytest.approx(2.0)


def test_camera_refilling_its_ring_is_amber():
    light = compute_state(_states(camera=_camera(buffered_frames=12)), NOW)

    assert light["state"] == "amber"
    assert light["cause"] == "camera refilling its ring"
    assert light["time_left_s"] == pytest.approx(0.1)


def test_amber_names_the_longest_wait():
    states = _states(
        ops=_ops("draining", since=NOW),
        iwr=_iwr(dumping=True, dump_started_at=NOW - 1.0),
    )
    light = compute_state(states, NOW)

    assert light["cause"] == "IWR6843 dumping"
    assert [cause["cause"] for cause in light["causes"]] == ["OPS243 draining", "IWR6843 dumping"]


@pytest.mark.parametrize(
    ("states", "cause"),
    [
        (_states(ops=None), "OPS243 radar is not connected"),
        (_states(ops=_ops(running=False)), "OPS243 radar is not running"),
        (_states(ops=_ops(serial_open=False)), "OPS243 serial link is closed"),
        (_states(ops=_ops(phase=None, since=None)), "OPS243 starting: not armed yet"),
        (_states(ops=_ops("stopped")), "OPS243 stopped"),
        (_states(iwr=_iwr(running=False)), "IWR6843 radar is not running"),
        (_states(iwr=_iwr(worker_alive=False)), "IWR6843 radar is not running"),
        (_states(iwr=_iwr(serial_open=False)), "IWR6843 serial link is closed"),
        (_states(iwr=_iwr(armed=False)), "IWR6843 not armed yet"),
        (_states(camera=_camera(running=False)), "camera is not running"),
        (_states(camera=_camera(latest_frame_age_s=None)), "camera frames stopped"),
        (_states(camera=_camera(latest_frame_age_s=3.0)), "camera frames stopped"),
        (
            _states(camera=_camera(resolved_size=[640, 400])),
            "camera is not in this setting (640x400 running, 1280x800 asked)",
        ),
        (
            _states(camera=_camera(controls_purpose="still_photo")),
            "camera is set for a still photo",
        ),
    ],
)
def test_a_missing_or_failed_sensor_is_red(states, cause):
    light = compute_state(states, NOW)

    assert light["state"] == "red"
    assert light["word"] == "NOT READY"
    assert light["cause"] == cause


def test_red_outranks_amber():
    states = _states(ops=_ops("dumping"), camera=_camera(running=False))

    assert compute_state(states, NOW)["cause"] == "camera is not running"


def test_setup_problems_are_red_and_come_first():
    states = _states(setup_problems=("no admitted setup",), camera=_camera(running=False))

    light = compute_state(states, NOW)
    assert light["cause"] == "no admitted setup"
    assert [cause["cause"] for cause in light["causes"]] == [
        "no admitted setup",
        "camera is not running",
    ]


def test_the_light_is_off_where_nothing_reports_readiness():
    light = ReadyLight().update(None, now=NOW)

    assert light["state"] == "off"


def test_each_change_is_logged_once_with_its_time(caplog):
    light = ReadyLight()
    caplog.set_level(logging.INFO, logger="openflight.ready_light")

    light.update(_states(), now=NOW)
    light.update(_states(), now=NOW + 0.2)
    light.update(_states(ops=_ops("dumping", since=NOW + 0.3)), now=NOW + 0.4)
    light.update(_states(ops=_ops("dumping", since=NOW + 0.3)), now=NOW + 0.6)
    light.update(_states(ops=_ops("draining", since=NOW + 1.0)), now=NOW + 1.1)
    light.update(_states(), now=NOW + 2.0)

    lines = [record.getMessage() for record in caplog.records]
    assert len(lines) == 4
    assert lines[0].startswith("[READY] SWING at ")
    assert "WAIT at" in lines[1] and "OPS243 dumping" in lines[1]
    assert "OPS243 draining" in lines[2]
    assert lines[3].startswith("[READY] SWING at ")


def test_state_since_is_the_time_of_the_change():
    light = ReadyLight()

    light.update(_states(), now=NOW)
    assert light.update(_states(), now=NOW + 5.0)["since"] == NOW
    assert light.update(_states(iwr=_iwr(armed=False)), now=NOW + 6.0)["since"] == NOW + 6.0


def test_a_swing_is_picked_up_once_across_its_edge_and_ops_dump():
    light = ReadyLight()

    light.swing_detected("edge", at=NOW)
    light.swing_detected("ops_dump", at=NOW + 0.05)
    swing = light.update(_states(), now=NOW + 0.1)["swing"]

    assert swing["id"] == 1
    assert swing["at"] == NOW
    assert swing["result"] is None

    light.swing_detected("edge", at=NOW + 12.0)
    assert light.update(_states(), now=NOW + 12.1)["swing"]["id"] == 2


def test_the_shot_result_reaches_its_swing():
    light = ReadyLight()

    light.swing_detected("edge", at=NOW)
    light.swing_result("shot", ball_speed_mph=141.26, at=NOW + 1.5)
    swing = light.update(_states(), now=NOW + 2.0)["swing"]

    assert swing["id"] == 1
    assert swing["result"] == {"kind": "shot", "text": "141.3 mph", "ball_speed_mph": 141.26}


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("no_radar_shot", "No radar shot"),
        ("not_a_shot", "Not a shot"),
        ("not_counted", "Not counted: setup not ready"),
        ("paused", "Not counted: paused"),
    ],
)
def test_a_swing_without_a_shot_says_so(kind, text):
    light = ReadyLight()

    light.swing_detected("edge", at=NOW)
    light.swing_result(kind, at=NOW + 1.0)

    assert light.update(_states(), now=NOW + 1.1)["swing"]["result"]["text"] == text


def test_a_result_with_no_swing_seen_is_its_own_swing():
    light = ReadyLight()

    light.swing_result("shot", ball_speed_mph=120.0, at=NOW)
    swing = light.update(_states(), now=NOW + 0.1)["swing"]

    assert swing["id"] == 1
    assert swing["result"]["kind"] == "shot"


def test_the_ball_hitting_the_net_does_not_replace_the_shot():
    """A real shot sounds twice: impact, then the net about a second later."""
    light = ReadyLight()

    light.swing_detected("edge", at=NOW)
    light.swing_detected("edge", at=NOW + 1.0)  # the net
    light.swing_result("shot", ball_speed_mph=120.0, at=NOW + 1.5)
    light.swing_detected("ops_dump", at=NOW + 1.6)  # the net's OPS dump
    light.swing_result("not_a_shot", at=NOW + 2.5)
    swing = light.update(_states(), now=NOW + 2.6)["swing"]

    assert swing["id"] == 1
    assert swing["result"]["kind"] == "shot"


def test_a_shot_replaces_an_earlier_non_shot_result_for_the_same_swing():
    light = ReadyLight()

    light.swing_detected("edge", at=NOW)
    light.swing_result("not_a_shot", at=NOW + 0.5)
    light.swing_result("shot", ball_speed_mph=99.0, at=NOW + 1.5)

    assert light.update(_states(), now=NOW + 2.0)["swing"]["result"]["kind"] == "shot"


def test_a_wait_an_extension_names_is_amber_and_red_still_outranks_it():
    light = compute_state(_states(amber_causes=("taking a face photo",)), NOW)
    assert (light["state"], light["word"], light["cause"]) == (
        "amber",
        "WAIT",
        "taking a face photo",
    )
    red = compute_state(_states(amber_causes=("taking a face photo",), setup_problems=("x",)), NOW)
    assert red["state"] == "red"


def _setup(camera_available=True, **sections):
    record = {
        "box": {"state": "confirmed"},
        "aim": {"state": "set"},
        "ball_range": {"state": "set"},
        "net_range": {"state": "default"},
        "scene": {"state": "not_set", "reason": "not set"},
    }
    record.update(sections)
    return {**record, "live": {"camera_available": camera_available}, "unapplied": {}}


def _look(state, at=NOW - 1.0):
    return {"state": state, "observed_at": at}


@pytest.mark.parametrize("state", ["not_seen", "outside_box"])
def test_ready_light_amber_when_ball_not_in_box(state):
    light = compute_state(_states(setup=_setup(), ball_look=_look(state)), NOW)

    words = {"not_seen": "no ball in the box", "outside_box": "ball outside the box"}[state]
    assert (light["state"], light["word"], light["cause"]) == ("amber", "WAIT", words)


@pytest.mark.parametrize(
    "support",
    [
        None,
        {"eligible": False},
        {"eligible": True, "state": "stabilizing"},
        {
            "eligible": True,
            "state": "stationary_image_candidate",
            "qualification": "image_plane_only",
            "time_basis": "observation_at",
        },
        {
            "eligible": True,
            "state": "stationary_image_candidate",
            "qualification": "image_plane_only",
            "time_basis": "host_callback_monotonic_ns",
            "captured_span_supported": False,
        },
        {
            "eligible": True,
            "state": "stationary_image_candidate",
            "qualification": "image_plane_only",
            "time_basis": "host_callback_monotonic_ns",
        },
    ],
)
def test_current_image_candidate_waits_for_stationary_support(support):
    look = {**_look("in_box"), "stationary_support": support}
    light = compute_state(_states(setup=_setup(), ball_look=look), NOW)
    assert light["state"] == "amber"
    assert light["cause"] == "waiting for a stationary ball look"


def test_stationary_image_support_clears_only_the_ball_wait():
    look = {
        **_look("in_box"),
        "stationary_support": {
            "eligible": True,
            "state": "stationary_image_candidate",
            "qualification": "image_plane_only",
            "time_basis": "host_callback_monotonic_ns",
            "captured_span_supported": True,
            "physical_ball_confirmed": False,
        },
    }
    assert compute_state(_states(setup=_setup(), ball_look=look), NOW)["state"] == "green"
    assert (
        compute_state(_states(setup=_setup(), ball_look=look, setup_problems=("test fault",)), NOW)[
            "state"
        ]
        == "red"
    )


@pytest.mark.parametrize("at", [NOW + 1, NOW - 6, None, float("nan"), "invalid"])
def test_stationary_support_never_turns_an_unfresh_look_green(at):
    look = {
        **_look("in_box", at=at),
        "stationary_support": {
            "eligible": True,
            "state": "stationary_image_candidate",
            "qualification": "image_plane_only",
            "time_basis": "host_callback_monotonic_ns",
            "captured_span_supported": True,
        },
    }
    light = compute_state(_states(setup=_setup(), ball_look=look), NOW)
    assert light["state"] == "amber"
    assert light["cause"] == "waiting for a fresh ball look"


@pytest.mark.parametrize(
    "look",
    [None, _look("not_seen", at=NOW - 31.0), _look("unknown")],
    ids=["no look yet", "too old", "unknown state"],
)
def test_no_fresh_look_says_nothing_about_the_ball(look):
    light = compute_state(_states(setup=_setup(), ball_look=look), NOW)

    assert light["state"] == "green"


@pytest.mark.parametrize("state", ["acquiring", "ambiguous", "unavailable"])
def test_unresolved_identity_is_amber_without_blocking_a_shot(state):
    light = compute_state(_states(setup=_setup(), ball_look=_look(state)), NOW)
    assert (light["state"], light["word"]) == ("amber", "WAIT")


def test_a_known_stale_live_look_is_amber_instead_of_a_ball_ready_indication():
    look = {**_look("unknown", at=NOW - 5.1), "observation_state": "stale"}
    light = compute_state(_states(setup=_setup(), ball_look=look), NOW)
    assert light["state"] == "amber"
    assert light["cause"] == "waiting for a fresh ball look"


_FAULT = {"camera_available": True, "setup_possible": False, "setup_fault": True}


@pytest.mark.parametrize(
    ("setup", "cause"),
    [
        (_setup(box={"state": "not_set", "reason": "not set"}), "box not set"),
        (
            {**_setup(), "unapplied": {"box": "the box is outside the 640x400 picture"}},
            "box not applied (the box is outside the 640x400 picture)",
        ),
        (
            {
                **_setup(box={"state": "not_set"}),
                "live": {**_FAULT, "setup_blocked_reason": "the tilt sensor did not start"},
            },
            "the tilt sensor did not start",
        ),
    ],
    ids=["no box", "box not applied", "tilt sensor fault"],
)
def test_a_box_that_cannot_be_used_says_only_setup_incomplete_not_the_ball(setup, cause):
    light = compute_state(_states(setup=setup, ball_look=_look("not_seen")), NOW)

    assert [c["cause"] for c in light["causes"]] == [f"setup incomplete: {cause}"]


@pytest.mark.parametrize("camera", [False, True], ids=["no camera", "no tilt sensor"])
def test_a_unit_that_cannot_set_up_has_no_setup_causes(camera):
    setup = _setup(camera_available=camera, box={"state": "not_set"}, aim={"state": "not_set"})
    if camera:
        setup["live"] = {**_FAULT, "setup_fault": False, "setup_blocked_reason": "no tilt sensor"}

    light = compute_state(
        _states(camera=_camera() if camera else None, setup=setup, ball_look=_look("not_seen")),
        NOW,
    )

    assert light["state"] == "green"


def test_a_section_the_run_does_not_need_is_not_incomplete():
    setup = _setup(ball_range={"state": "not_set", "reason": "not set"})

    assert compute_state(_states(setup=setup), NOW)["state"] == "red"
    light = compute_state(_states(setup=setup, setup_optional=("ball_range",)), NOW)
    assert light["state"] == "green"


def test_sensor_faults_come_before_setup_incomplete():
    setup = _setup(box={"state": "not_set"})

    light = compute_state(_states(camera=_camera(running=False), setup=setup), NOW)

    assert [cause["cause"] for cause in light["causes"]] == [
        "camera is not running",
        "setup incomplete: box not set",
    ]


def test_an_extensions_setup_causes_are_red_or_amber():
    states = _states(setup=_setup(), setup_causes=(("amber", "free play paused"),))
    assert compute_state(states, NOW)["cause"] == "free play paused"

    states = _states(setup=_setup(), setup_causes=(("red", "no admitted setup"),))
    assert compute_state(states, NOW)["state"] == "red"


NEEDS = json.loads(
    (
        Path(__file__).resolve().parents[1] / "ui/src/components/setup/setupNeedsCases.json"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", NEEDS["cases"], ids=[case["name"] for case in NEEDS["cases"]])
def test_setup_incomplete_agrees_with_the_setup_screens_needs_setup(case):
    setup = {
        **NEEDS["base"],
        **case["sections"],
        "live": {
            "camera_available": case["camera"],
            "setup_possible": case.get("possible", True),
            "setup_blocked_reason": case.get("reason"),
            "setup_fault": case.get("fault", False),
        },
        "unapplied": case["unapplied"],
    }

    light = compute_state(_states(setup=setup, ball_look=_look("in_box")), NOW)

    setup_reds = [c["cause"] for c in light["causes"] if c["cause"].startswith("setup incomplete")]
    assert setup_reds == ([case["cause"]] if case["cause"] else [])
    # a fault holds the light red, though the screen has nothing to offer
    assert bool(setup_reds) == (case["needs"] or case.get("fault", False))
