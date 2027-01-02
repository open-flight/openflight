"""The debug panel's per-shot diagnostics and per-radar settings (pure builders).

The shot cases are made-up values in the shape of the 2026-12-25 studio
session's shots: an on-time range fire, an early leave fire the board saw no
ball on, a backswing fire with no OPS transition, and a shot with no IWR data.
"""

import json
import math

import pytest

from openflight.debug_diagnostics import (
    CLIPPED_WARN_PCT,
    EARLY_TRIGGER_MS,
    build_radar_settings,
    build_shot_diagnostics,
)

ROW_KEYS = [
    "trigger_timing",
    "fire_rule",
    "ball_seen",
    "launch_angle",
    "board_verdict",
    "ops_clipping",
    "smash",
]


def _rows(diagnostics: dict) -> dict:
    return {row["key"]: row for row in diagnostics["rows"]}


def _onboard(verdict: str, *, value=14.2, implausible=False, fallback=False) -> dict:
    return {
        "verdict": verdict,
        "club_points": 6,
        "ball_points": 4,
        "metrics": {
            "vertical_launch": {
                "value": value,
                "usable": value is not None and not implausible,
                "implausible": implausible,
                "fallback": fallback,
            }
        },
    }


def _no_ball(*, no_ball: bool, score_db: float, line_why: str, ready: bool = True) -> dict:
    return {
        "verdict": {
            "ready": ready,
            "why": "ok" if ready else "short",
            "no_ball": no_ball,
            "score_db": score_db,
            "line_why": line_why,
        },
        "ops_ball_fits": True,
        "practice_swing": False,
    }


ON_TIME_RANGE_FIRE = {
    "shot": {
        "ball_speed_mph": 112.4,
        "club_speed_mph": 84.1,
        "club_speed_source": "ops",
        "launch_angle_vertical_source": "radar",
        "iwr6843_onboard": _onboard("partial"),
    },
    "ops": {
        "impact_offset_from_trigger_ms": 3.2,
        "impact_source": "ops_transition",
        "impact_reason": "club_to_ball_transition",
        "clipped_fraction": 0.011,
    },
    "iwr": {
        "fire_record": {"valid": True, "source": "range", "cause": "crossing"},
        "no_ball": _no_ball(no_ball=False, score_db=8.6, line_why="adopt"),
        "measurement": {"status": "accepted", "launch_angle_deg": 15.03},
    },
}

EARLY_LEAVE_FIRE = {
    "shot": {
        "ball_speed_mph": 96.0,
        "club_speed_mph": 91.5,
        "club_speed_source": "ops",
        "launch_angle_vertical_source": "estimated",
        "iwr6843_onboard": _onboard("invalid", value=None),
    },
    "ops": {
        "impact_offset_from_trigger_ms": 41.3,
        "impact_source": "ops_transition",
        "impact_reason": "club_to_ball_transition",
        "clipped_fraction": 0.0,
    },
    "iwr": {
        "fire_record": {"valid": True, "source": "leave", "cause": "none"},
        "no_ball": _no_ball(no_ball=True, score_db=1.4, line_why="none"),
        "measurement": {"status": "rejected_track_quality", "launch_angle_deg": None},
    },
}

BACKSWING_FIRE = {
    "shot": {
        "ball_speed_mph": 31.0,
        "club_speed_mph": None,
        "club_speed_source": None,
        "launch_angle_vertical_source": "estimated",
        "iwr6843_onboard": _onboard("invalid", value=None),
    },
    "ops": {
        "impact_offset_from_trigger_ms": 0.0,
        "impact_source": "sound_trigger",
        "impact_reason": "no_club_transition_candidate",
        "clipped_fraction": 0.22,
    },
    "iwr": {
        "fire_record": {"valid": True, "source": "leave", "cause": "none"},
        "no_ball": _no_ball(no_ball=True, score_db=0.3, line_why="few"),
        "measurement": {"status": "rejected_by_ball_tracker", "launch_angle_deg": None},
    },
}

NO_IWR_SHOT = {
    "shot": {
        "ball_speed_mph": 140.2,
        "club_speed_mph": 98.0,
        "club_speed_source": "ops",
        "launch_angle_vertical_source": "estimated",
        "iwr6843_onboard": None,
    },
    "ops": {
        "impact_offset_from_trigger_ms": -8.4,
        "impact_source": "ops_transition",
        "impact_reason": "club_to_ball_transition",
        "clipped_fraction": 0.004,
    },
    "iwr": None,
}


def _build(case: dict) -> dict:
    return build_shot_diagnostics(case["shot"], ops=case["ops"], iwr=case["iwr"])


class TestShotDiagnostics:
    def test_always_returns_the_same_rows_in_the_same_order(self):
        for case in (ON_TIME_RANGE_FIRE, EARLY_LEAVE_FIRE, BACKSWING_FIRE, NO_IWR_SHOT):
            diagnostics = _build(case)
            assert [row["key"] for row in diagnostics["rows"]] == ROW_KEYS
            for row in diagnostics["rows"]:
                assert set(row) == {"key", "label", "state", "summary", "detail"}
                assert row["state"] in {"ok", "warn", "bad", "unknown"}
            json.dumps(diagnostics, allow_nan=False)

    def test_on_time_range_fire(self):
        rows = _rows(_build(ON_TIME_RANGE_FIRE))

        assert rows["trigger_timing"]["state"] == "ok"
        assert rows["trigger_timing"]["summary"] == "on time"
        assert rows["trigger_timing"]["detail"] == "OPS impact 3 ms after the trigger"
        assert rows["fire_rule"]["state"] == "ok"
        assert rows["fire_rule"]["summary"] == "range"
        assert rows["fire_rule"]["detail"] == "cause crossing"
        assert rows["ball_seen"]["state"] == "ok"
        assert rows["ball_seen"]["summary"] == "ball seen"
        assert rows["ball_seen"]["detail"] == "score 8.6 dB, line adopt"
        assert rows["launch_angle"]["state"] == "ok"
        assert rows["launch_angle"]["summary"] == "IWR board"
        assert rows["launch_angle"]["detail"] == "Pi estimator accepted 15.0° (logged only)"
        assert rows["board_verdict"]["state"] == "warn"
        assert rows["board_verdict"]["summary"] == "partial"
        assert rows["board_verdict"]["detail"] == "club 6 pts, ball 4 pts"
        assert rows["ops_clipping"]["state"] == "ok"
        assert rows["ops_clipping"]["summary"] == "1.1%"
        assert rows["smash"]["state"] == "ok"
        assert rows["smash"]["summary"] == "1.34"

    def test_early_leave_fire_with_no_ball_seen(self):
        diagnostics = _build(EARLY_LEAVE_FIRE)
        rows = _rows(diagnostics)

        assert rows["trigger_timing"]["state"] == "bad"
        assert rows["trigger_timing"]["summary"] == "early"
        assert rows["trigger_timing"]["detail"] == "OPS impact 41 ms after the trigger"
        assert rows["fire_rule"]["state"] == "warn"
        assert rows["fire_rule"]["summary"] == "leave"
        assert rows["ball_seen"]["state"] == "bad"
        assert rows["ball_seen"]["summary"] == "no ball seen"
        assert rows["ball_seen"]["detail"] == "score 1.4 dB, line none"
        assert rows["launch_angle"]["state"] == "warn"
        assert rows["launch_angle"]["summary"] == "estimated"
        assert rows["launch_angle"]["detail"] == (
            "board verdict invalid; Pi estimator rejected_track_quality"
        )
        assert rows["board_verdict"]["state"] == "bad"
        assert rows["board_verdict"]["summary"] == "invalid"
        assert diagnostics["values"]["impact_offset_from_trigger_ms"] == 41.3
        assert diagnostics["values"]["fire_source"] == "leave"
        assert diagnostics["values"]["no_ball"] is True

    def test_backswing_fire_with_no_ops_transition(self):
        rows = _rows(_build(BACKSWING_FIRE))

        assert rows["trigger_timing"]["state"] == "warn"
        assert rows["trigger_timing"]["summary"] == "no impact found in the buffer"
        assert rows["trigger_timing"]["detail"] == "no club transition candidate"
        assert rows["ball_seen"]["state"] == "bad"
        assert rows["ops_clipping"]["state"] == "warn"
        assert rows["ops_clipping"]["summary"] == "22.0%"
        assert rows["smash"]["state"] == "unknown"
        assert rows["smash"]["summary"] is None
        assert rows["smash"]["detail"] == "no club speed"

    def test_shot_with_no_iwr_data(self):
        rows = _rows(_build(NO_IWR_SHOT))

        assert rows["trigger_timing"]["state"] == "ok"
        assert rows["trigger_timing"]["detail"] == "OPS impact 8 ms before the trigger"
        for key in ("fire_rule", "ball_seen", "board_verdict"):
            assert rows[key] == {
                "key": key,
                "label": rows[key]["label"],
                "state": "unknown",
                "summary": None,
                "detail": None,
            }
        assert rows["launch_angle"]["state"] == "warn"
        assert rows["launch_angle"]["summary"] == "estimated"
        assert rows["launch_angle"]["detail"] is None
        assert rows["smash"]["state"] == "ok"
        assert rows["smash"]["summary"] == "1.43"

    def test_nothing_known_gives_unknown_rows_and_never_raises(self):
        for shot, ops, iwr in (
            ({}, None, None),
            ({"ball_speed_mph": None}, {}, {}),
            ({"iwr6843_onboard": "broken"}, {"clipped_fraction": "x"}, {"fire_record": 3}),
            (None, None, {"no_ball": {"verdict": None}, "measurement": {}}),
        ):
            diagnostics = build_shot_diagnostics(shot, ops=ops, iwr=iwr)
            assert [row["key"] for row in diagnostics["rows"]] == ROW_KEYS
            assert all(row["state"] == "unknown" for row in diagnostics["rows"])
            assert all(row["summary"] is None for row in diagnostics["rows"])

    @pytest.mark.parametrize(
        ("offset_ms", "state", "summary"),
        [
            (EARLY_TRIGGER_MS - 0.1, "ok", "on time"),
            (EARLY_TRIGGER_MS, "bad", "early"),
            (-21.0, "ok", "on time"),
            (0.2, "ok", "on time"),
        ],
    )
    def test_early_threshold(self, offset_ms, state, summary):
        row = _rows(
            build_shot_diagnostics(
                {},
                ops={"impact_offset_from_trigger_ms": offset_ms, "impact_source": "ops_transition"},
            )
        )["trigger_timing"]

        assert (row["state"], row["summary"]) == (state, summary)

    def test_impact_at_the_trigger_reads_as_such(self):
        row = _rows(
            build_shot_diagnostics(
                {}, ops={"impact_offset_from_trigger_ms": 0.2, "impact_source": "ops_transition"}
            )
        )["trigger_timing"]

        assert row["detail"] == "OPS impact at the trigger"

    def test_invalid_fire_record_is_unknown(self):
        row = _rows(
            build_shot_diagnostics(
                {}, iwr={"fire_record": {"valid": False, "source": "range", "cause": "end"}}
            )
        )["fire_rule"]

        assert row["state"] == "unknown"
        assert row["summary"] is None

    def test_verdict_not_ready_is_unknown_with_its_reason(self):
        row = _rows(
            build_shot_diagnostics(
                {},
                iwr={"no_ball": _no_ball(no_ball=True, score_db=0.0, line_why="none", ready=False)},
            )
        )["ball_seen"]

        assert row["state"] == "unknown"
        assert row["summary"] == "verdict not ready"
        assert row["detail"] == "short"

    def test_non_finite_score_is_left_out(self):
        diagnostics = build_shot_diagnostics(
            {}, iwr={"no_ball": _no_ball(no_ball=True, score_db=-math.inf, line_why="none")}
        )

        assert _rows(diagnostics)["ball_seen"]["detail"] == "line none"
        assert diagnostics["values"]["no_ball_score_db"] is None
        json.dumps(diagnostics, allow_nan=False)

    @pytest.mark.parametrize(
        ("onboard", "detail"),
        [
            (_onboard("partial", value=None), "board angle missing"),
            (_onboard("partial", implausible=True), "board angle implausible"),
            (_onboard("partial", fallback=True), "board angle from the fallback tee"),
        ],
    )
    def test_estimated_angle_says_why_the_board_angle_was_withheld(self, onboard, detail):
        row = _rows(
            build_shot_diagnostics(
                {"launch_angle_vertical_source": "estimated", "iwr6843_onboard": onboard}
            )
        )["launch_angle"]

        assert row["state"] == "warn"
        assert row["detail"] == detail

    @pytest.mark.parametrize(
        ("source", "state", "summary"),
        [("camera", "ok", "camera"), ("radar", "ok", "radar"), ("mock", "unknown", "simulated")],
    )
    def test_other_angle_sources(self, source, state, summary):
        row = _rows(build_shot_diagnostics({"launch_angle_vertical_source": source}))[
            "launch_angle"
        ]

        assert (row["state"], row["summary"]) == (state, summary)

    @pytest.mark.parametrize(
        ("ball", "club", "state", "summary"),
        [
            (150.0, 100.0, "ok", "1.50"),
            (155.0, 100.0, "warn", "1.55"),
            (192.0, 100.0, "bad", "not believable"),
            (60.0, 100.0, "bad", "not believable"),
            (100.0, 0.0, "unknown", None),
        ],
    )
    def test_smash_uses_the_existing_limits(self, ball, club, state, summary):
        row = _rows(build_shot_diagnostics({"ball_speed_mph": ball, "club_speed_mph": club}))[
            "smash"
        ]

        assert (row["state"], row["summary"]) == (state, summary)

    def test_unbelievable_smash_names_the_ratio_and_the_limits(self):
        row = _rows(build_shot_diagnostics({"ball_speed_mph": 192.0, "club_speed_mph": 100.0}))[
            "smash"
        ]

        assert row["detail"] == "1.92, outside 0.8-1.6: doubt both speeds"

    def test_smash_says_when_the_club_speed_is_the_iwrs(self):
        row = _rows(
            build_shot_diagnostics(
                {"ball_speed_mph": 120.0, "club_speed_mph": 90.0, "club_speed_source": "iwr6843"}
            )
        )["smash"]

        assert row["detail"] == "club speed from the IWR6843"

    def test_clipping_threshold(self):
        below = build_shot_diagnostics({}, ops={"clipped_fraction": (CLIPPED_WARN_PCT - 0.1) / 100})
        above = build_shot_diagnostics({}, ops={"clipped_fraction": CLIPPED_WARN_PCT / 100})

        assert _rows(below)["ops_clipping"]["state"] == "ok"
        assert _rows(above)["ops_clipping"]["state"] == "warn"
        assert above["values"]["clipped_pct"] == pytest.approx(CLIPPED_WARN_PCT)


class TestRadarSettings:
    def test_self_triggered_rolling_buffer_kiosk(self):
        settings = build_radar_settings(
            ops={
                "connected": True,
                "port": "/dev/ttyAMA0",
                "transmit_power": 3,
                "min_magnitude": None,
                "pre_trigger_segments": 16,
                "sample_rate_ksps": 30,
                "trigger_source": "iwr6843",
            },
            iwr={
                "enabled": True,
                "firmware": {"version": "1.0.6", "git": "abc1234", "variant": "l3", "built": "x"},
                "self_trigger": "triggerCfg 41 2.0 1",
                "tee_slant_range_m": 2.0,
                "ball_snr": None,
            },
        )

        assert settings["ops243"] == {
            "connected": True,
            "port": "/dev/ttyAMA0",
            "transmit_power": 3,
            "min_magnitude": None,
            "pre_trigger_segments": 16,
            "pre_trigger_ms": pytest.approx(68.3, abs=0.05),
            "sample_rate_ksps": 30,
            "trigger_source": "iwr6843",
        }
        assert settings["iwr6843"] == {
            "enabled": True,
            "firmware": "1.0.6",
            "self_trigger": True,
            "self_trigger_bin": 41,
            "self_trigger_snr": 2.0,
            "tee_m": 2.0,
            "ball_snr": None,
            "error": None,
            "radio": None,
        }
        json.dumps(settings, allow_nan=False)

    def test_iwr_without_self_trigger(self):
        settings = build_radar_settings(
            ops=None, iwr={"enabled": True, "self_trigger": None, "tee_slant_range_m": 1.8}
        )

        assert settings["iwr6843"]["self_trigger"] is False
        assert settings["iwr6843"]["self_trigger_bin"] is None
        assert settings["iwr6843"]["self_trigger_snr"] is None
        assert settings["iwr6843"]["tee_m"] == 1.8
        assert settings["iwr6843"]["firmware"] is None

    def test_iwr_not_enabled_knows_nothing(self):
        settings = build_radar_settings(ops=None, iwr={"enabled": False, "error": "no port"})

        assert settings["iwr6843"] == {
            "enabled": False,
            "firmware": None,
            "self_trigger": None,
            "self_trigger_bin": None,
            "self_trigger_snr": None,
            "tee_m": None,
            "ball_snr": None,
            "error": "no port",
            "radio": None,
        }

    def test_the_radio_country_is_reported_also_when_it_keeps_the_radar_off(self):
        radio = {"country": "JP", "transmit": False, "notice": "blocked", "profile": None}
        settings = build_radar_settings(
            ops=None, iwr={"enabled": False, "error": "IWR6843 not started", "radio": radio}
        )

        assert settings["iwr6843"]["enabled"] is False
        assert settings["iwr6843"]["radio"] == radio

    def test_a_running_radar_reports_its_radio_country(self):
        radio = {"country": "SE", "transmit": True, "notice": None, "profile": "wide"}
        settings = build_radar_settings(ops=None, iwr={"enabled": True, "radio": radio})

        assert settings["iwr6843"]["radio"] == radio

    def test_unknown_ops_values_stay_unknown(self):
        settings = build_radar_settings(
            ops={
                "connected": False,
                "transmit_power": object(),
                "min_magnitude": True,
                "pre_trigger_segments": "16",
                "sample_rate_ksps": None,
            },
            iwr=None,
        )

        assert settings["ops243"] == {
            "connected": False,
            "port": None,
            "transmit_power": None,
            "min_magnitude": None,
            "pre_trigger_segments": None,
            "pre_trigger_ms": None,
            "sample_rate_ksps": None,
            "trigger_source": None,
        }
        assert settings["iwr6843"]["enabled"] is False

    def test_unparseable_self_trigger_command_keeps_the_switch_only(self):
        settings = build_radar_settings(
            ops=None, iwr={"enabled": True, "self_trigger": "triggerCfg auto"}
        )

        assert settings["iwr6843"]["self_trigger"] is True
        assert settings["iwr6843"]["self_trigger_bin"] is None
        assert settings["iwr6843"]["self_trigger_snr"] is None
