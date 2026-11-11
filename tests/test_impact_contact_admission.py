"""A measured departure bracket cannot silently become a different midpoint."""

import json

import pytest
from test_camera_impact_placement import (
    FPS,
    SCENE,
    orientation,
    prepare,
    render,
    renderer_contact as renderer_contact,
    write_session,
)

from openflight.camera import impact_live, impact_placement, impact_session


@pytest.fixture
def capture():
    return render(strike_u=8.0, strike_v=-11.0)


def test_contradictory_measured_bracket_refuses_contact(capture):
    instant = {
        "last_rest_frame": 16,
        "fraction": 0.5,
        "fraction_sigma": 0.03,
        "source": "ball_departure_extrapolation",
        "time_basis": "exposure_centres",
    }
    record = {**instant, "status": "measured", "sigma_ms": 0.1}
    instant = impact_session.shot_contact_instant(
        {"camera_fallback_launch": {"contact": record}}, FPS
    )
    prepared = prepare(*capture, contact_instant=instant)
    assert prepared.contact.status == "rejected"
    assert prepared.contact.reason == "ball_departure_bracket_disagrees_with_contact"
    assert "f16" in prepared.contact_fraction_note
    assert "f14" in prepared.contact_fraction_note
    result = impact_placement.place_impact(prepared, orientation(), scene=SCENE)
    assert result.status == "rejected"
    assert result.diagnostics["contact_fraction_note"] == prepared.contact_fraction_note


def test_missing_instant_preserves_independent_bracket_midpoint(capture):
    prepared = prepare(*capture)
    assert prepared.contact.status == "ok"
    assert prepared.contact.last_rest_frame == 14
    assert prepared.contact_fraction_source == "uniform_midpoint"
    assert prepared.contact_fraction == 0.5


def test_agreeing_instant_keeps_its_fraction(capture):
    prepared = prepare(
        *capture,
        contact_instant={
            "last_rest_frame": 14,
            "fraction": 0.25,
            "fraction_sigma": 0.03,
            "source": "ball_departure_extrapolation",
            "time_basis": "exposure_centres",
        },
    )
    assert prepared.contact.status == "ok"
    assert prepared.contact_fraction_source == "ball_departure_extrapolation"
    assert prepared.contact_fraction == 0.25


def test_explicit_fraction_override_preserves_research_control(capture):
    prepared = prepare(
        *capture,
        contact_fraction=0.3,
        contact_instant={"last_rest_frame": 16, "fraction": 0.5, "time_basis": "exposure_centres"},
    )
    assert prepared.contact.status == "ok"
    assert prepared.contact_fraction_source == "given"
    assert prepared.contact_fraction == 0.3


def test_live_caller_refuses_contradictory_bracket_before_placement(tmp_path, monkeypatch):
    root = write_session(tmp_path)
    clip = impact_session.find_clips(root)[0]
    run = impact_session.read_run(clip.run_dir)
    shot = run.shots[1]
    shot["camera_fallback_launch"] = {
        "status": "estimated",
        "contact": {
            "status": "measured",
            "clock": "sensor_timestamp_ns",
            "last_rest_frame": 16,
            "fraction": 0.5,
            "sigma_ms": 0.1,
            "time_basis": "exposure_centres",
            "source": "ball_departure_extrapolation",
        },
    }

    def forbidden(*_args, **_kwargs):
        pytest.fail("contradictory contact reached placement")

    monkeypatch.setattr(impact_placement, "place_clip", forbidden)
    reading = impact_live.LiveAnalyser().analyse(
        {
            "session_uuid": run.start["session_uuid"],
            "shot_number": 1,
            "clip_path": str(clip.path),
            "shot": shot,
            "start": run.start["config"],
            "handedness": "right",
        }
    )
    assert reading["status"] == "rejected"
    assert reading["height_status"] == "rejected"
    assert reading["reason_code"] == "ball_departure_bracket_disagrees_with_contact"
    assert reading["reason"] == "the contact estimates disagree"
    assert reading.get("impact_offset_mm") is None
    assert reading.get("impact_height_mm") is None
    assert "f16" in reading["contact_input_decision"]["note"]
    json.dumps(reading, allow_nan=False)


@pytest.mark.parametrize(
    "changes",
    [
        {"last_rest_frame": 99},
        {"last_rest_frame": True},
        {"fraction": float("nan")},
        {"fraction": -0.1},
        {"fraction": True},
        {"time_basis": "exposure_ends"},
        {"clock": "host_monotonic_ns"},
    ],
)
def test_unadmitted_instant_keeps_existing_midpoint_handling(capture, changes):
    instant = {"last_rest_frame": 16, "fraction": 0.5, "time_basis": "exposure_centres", **changes}
    prepared = prepare(*capture, contact_instant=instant)
    assert prepared.contact.status == "ok"
    assert prepared.contact_fraction_source == "uniform_midpoint"
    assert prepared.contact_fraction_note.endswith("midpoint kept")


def test_unsupported_clock_survives_adapter_without_new_contradiction_rejection(capture):
    instant = impact_session.shot_contact_instant(
        {
            "camera_fallback_launch": {
                "contact": {
                    "status": "measured",
                    "last_rest_frame": 16,
                    "fraction": 0.5,
                    "time_basis": "exposure_centres",
                    "clock": "host_monotonic_ns",
                }
            }
        },
        FPS,
    )
    assert instant["clock"] == "host_monotonic_ns"
    prepared = prepare(*capture, contact_instant=instant)
    assert prepared.contact.status == "ok"
    assert prepared.contact_fraction_source == "uniform_midpoint"
    assert prepared.contact_fraction_note.endswith("midpoint kept")


@pytest.mark.parametrize(
    "launch, reason",
    [
        (None, "no_camera_fallback_launch"),
        (
            {"status": "withheld_residual", "reason": "named fit refusal"},
            "no_departure_contact_record",
        ),
        (
            {"contact": {"status": "not_measured", "reason": "no flight witness"}},
            "departure_contact_not_measured",
        ),
        (
            {"contact": {"status": "measured", "time_basis": "exposure_ends"}},
            "departure_contact_time_basis_not_supported",
        ),
    ],
)
def test_prepare_exposes_why_no_instant_was_eligible(tmp_path, launch, reason):
    clip = impact_session.find_clips(write_session(tmp_path))[0]
    run = impact_session.read_run(clip.run_dir)
    run.shots[1]["camera_fallback_launch"] = launch
    impact_session.prepare_clip(clip, {clip.run_dir: run}, {}, impact_session.Options())
    decision = clip.extra["contact_input_decision"]
    assert decision["instant_eligible"] is False
    assert decision["instant_eligibility_reason"] == reason
    assert decision["producer_reason"] == (launch or {}).get("reason")
    assert decision["fraction_source"] == "uniform_midpoint"
    assert clip.prepared.contact.status == "ok"
