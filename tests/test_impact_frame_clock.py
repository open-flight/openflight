"""Actual capture cadence in the active impact placement path."""

from dataclasses import replace

import numpy as np
import pytest
from test_camera_impact_placement import (
    FPS,
    place,
    prepare,
    render,
    renderer_contact as renderer_contact,
    write_session,
)

from openflight.camera import (
    dynamic_lie as dl,
    impact_location as il,
    impact_placement as ip,
    impact_session as session,
)


def test_placer_uses_actual_irregular_exposure_centres():
    frames, ball = render(strike_u=8.0, strike_v=-11.0)
    shot = prepare(frames, ball)
    stamps = tuple(
        10**18 + i * 4_000_000 + (4_000_000 if i >= 15 else 0) for i in range(len(frames))
    )
    shot = replace(
        shot,
        contact_time_basis="exposure_centres",
        contact_fraction=0.25,
        frame_timestamps_ns=stamps,
        frame_exposure_us=(400.0,) * len(frames),
    )
    placer = ip._Placer(shot, ip.ClubModel.for_club(shot.club))
    assert placer._time(14) == pytest.approx(56.2)
    assert placer._time(15) == pytest.approx(64.2)
    assert placer.contact_ms(0.25) == pytest.approx(58.2)


@pytest.fixture
def capture():
    return render(strike_u=8.0, strike_v=-11.0)


def clock(frames, *, epoch=10**18, gap=8_000_000):
    return tuple(
        epoch + i * 4_000_000 + (gap - 4_000_000 if i >= 15 else 0) for i in range(len(frames))
    )


def measured(sigma_ms=0.8, **kwargs):
    return {
        "last_rest_frame": 14,
        "fraction": 0.25,
        "time_basis": "exposure_centres",
        "source": "measured",
        "sigma_ms": sigma_ms,
        "fraction_sigma": 0.99,
        **kwargs,
    }


def timed(capture, **kwargs):
    frames, ball = capture
    kwargs.setdefault("frame_timestamps_ns", clock(frames))
    kwargs.setdefault("frame_exposure_us", (400.0,) * len(frames))
    return prepare(frames, ball, **kwargs)


def test_local_sigma_depth_and_epoch_invariance(capture):
    shot = timed(capture, contact_instant=measured())
    shifted = timed(
        capture,
        frame_timestamps_ns=clock(capture[0], epoch=10**18 + 1234567890123),
        contact_instant=measured(),
    )
    assert shot.contact_fraction_sigma == pytest.approx(0.1)
    assert shot.contact_ms() == shifted.contact_ms() == pytest.approx(58.2)
    assert shot.frame_time_ms(14.5) == pytest.approx(60.2)
    assert shot.depth_ratio(14.5) == pytest.approx(
        1 + shot.club_speed_mps * il.POST_IMPACT_SPEED_FRACTION * 2 / shot.ball_range_mm
    )
    assert shot.frame_clock_source == "sensor_timestamp_model_centres"


def test_prior_retains_distinct_end_exposure_basis(capture):
    shot = timed(capture)
    centre = replace(shot, contact_time_basis="exposure_centres")
    assert shot.contact_ms() - centre.contact_ms() == pytest.approx(0.2)
    assert shot.contact_fraction_source == "uniform_midpoint"


def test_variable_exposure_uses_both_bracket_centres_and_ends(capture):
    exposures = [400.0] * len(capture[0])
    exposures[15] = 1200.0
    shot = timed(capture, frame_exposure_us=exposures, contact_instant=measured())
    assert shot.contact_ms() == pytest.approx(58.3)
    assert shot.contact_fraction_sigma == pytest.approx(0.8 / 8.4)
    assert shot.frame_exposure_ms(15) == 1.2
    assert replace(shot, contact_time_basis=None).contact_ms() == pytest.approx(58.6)


@pytest.mark.parametrize(
    "kind",
    [
        "short",
        "duplicate",
        "float",
        "early",
        "late",
        "bad_exposure",
        "short_exposure",
        "centres_reverse",
    ],
)
def test_invalid_present_capture_clock_rejects(capture, kind):
    stamps = list(clock(capture[0]))
    exposures = [400.0] * len(stamps)
    if kind == "short":
        stamps.pop()
    elif kind == "duplicate":
        stamps[15] = stamps[14]
    elif kind == "float":
        stamps = [float(t) for t in stamps]
    elif kind == "early":
        stamps[0] = 0
    elif kind == "late":
        stamps[-1] = stamps[-2]
    elif kind == "bad_exposure":
        exposures[-1] = float("nan")
    elif kind == "short_exposure":
        exposures.pop()
    elif kind == "centres_reverse":
        exposures[0] = 100000.0
    shot = timed(capture, frame_timestamps_ns=stamps, frame_exposure_us=exposures)
    assert shot.contact.status == "rejected"
    assert shot.frame_clock_error
    result = place(shot)
    assert result.status == "rejected"
    assert result.diagnostics["frame_clock_source"] == "invalid_capture_frame_clock"


def test_missing_clock_keeps_labelled_legacy_math(capture):
    shot = prepare(*capture)
    assert shot.frame_clock_source == "legacy_uniform_fps"
    assert shot.contact_ms() == pytest.approx((14.5 * 1000 / FPS) + shot.exposure_us / 1000)
    assert shot.depth_ratio(14) == pytest.approx(
        1 - shot.club_speed_mps * 0.5 * 1000 / FPS / shot.ball_range_mm
    )
    exposures = [400.0] * len(capture[0])
    exposures[-1] = 800.0
    assert (
        prepare(*capture, frame_exposure_us=exposures).frame_clock_error
        == "variable_frame_exposure_without_timestamps"
    )


def test_rejected_instant_cannot_replace_sigma(capture):
    shot = timed(capture, contact_instant=measured(last_rest_frame=99, source="uniform_midpoint"))
    assert shot.contact_fraction_sigma is None
    assert shot.contact_fraction_source == "uniform_midpoint"


def test_actual_bracket_gap_refuses_before_fitting(capture):
    shot = timed(capture, frame_timestamps_ns=clock(capture[0], gap=30_000_000))
    result = place(shot)
    assert result.status == "rejected"
    assert result.reason == "bracket_spans_30.0_ms"
    assert result.diagnostics["bracket_duration_ms"] == pytest.approx(30)


def test_archive_prepare_caller_passes_actual_arrays(tmp_path):
    root = write_session(tmp_path)
    clip = session.find_clips(root)[0]
    runs = {clip.run_dir: session.read_run(clip.run_dir)}
    session.prepare_clip(clip, runs, {}, session.Options())
    assert clip.prepared is not None, clip.error
    with np.load(clip.path / "frames.npz") as archive:
        assert clip.prepared.frame_timestamps_ns == tuple(archive["sensor_timestamp_ns"])
        assert clip.prepared.frame_exposure_us == tuple(archive["exposure_us"])
    assert clip.prepared.frame_clock_source == "sensor_timestamp_model_centres"


@pytest.mark.parametrize("fps", [250.0, 300.0, 400.0])
def test_uniform_clock_window_and_background_parity(capture, fps):
    frames, ball = capture
    legacy = prepare(frames, ball, fps=fps)
    sensor = prepare(
        frames,
        ball,
        fps=fps,
        frame_timestamps_ns=tuple(10**18 + round(i * 1e9 / fps) for i in range(len(frames))),
    )
    assert sensor.window == legacy.window
    if legacy.window:
        assert sensor.background_stop(sensor.window[0]) == legacy.background_stop(legacy.window[0])
    for index in (14, 15):
        assert sensor.frame_time_ms(index) == pytest.approx(legacy.frame_time_ms(index), abs=1e-6)


def test_motion_weights_toe_speeds_and_chord_use_actual_spacing(capture):
    shot = timed(capture, contact_instant=measured())
    placer = ip._Placer(shot, ip.ClubModel.for_club(shot.club))
    inputs = ip._Inputs(0, 27, 0, 0, 0, shot.ball_range_mm, shot.club_speed_mps, 0, 0, 10, 4, 0.25)
    before, after = placer.weights(inputs, (14, 15))
    assert after == pytest.approx(2 / (2 + 6 * il.POST_IMPACT_SPEED_FRACTION))
    assert before + after == pytest.approx(1)
    masks = {}
    for index, edge in [(14, 10), (15, 26)]:
        mask = np.zeros((3, 30), dtype=bool)
        mask[1, edge] = True
        masks[index] = mask
    speeds = il.toe_speeds(shot, il.MaskReport(masks, {}, {}))
    assert speeds[14] == pytest.approx(2 * shot.mm_per_px(14))
    terms = il.bracket_chord_terms_mm(shot, 14, 15)
    radius = il.ARC_RADIUS_MM / np.cos(np.radians(il.SWING_PLANE_DEG))
    assert terms["arc_chord_mm"] == pytest.approx(
        shot.club_speed_mps**2 * 2 * 6 * il.POST_IMPACT_SPEED_FRACTION / (2 * radius)
    )


def test_dynamic_lie_extrapolates_on_actual_local_clock(capture, monkeypatch):
    shot = timed(capture, contact_instant=measured())
    mask = np.ones(shot.frames.shape[1:], dtype=bool)
    shot = replace(shot, masks=il.MaskReport({13: mask, 14: mask}, {}, {}))
    monkeypatch.setattr(dl, "_shaft_line", lambda *_: (np.array([[0.0, 0.0], [1.0, 1.0]]), {}))
    angles = iter([60.0, 62.0])
    monkeypatch.setattr(dl, "plane_lie_deg", lambda *_: next(angles))
    result = dl.estimate_dynamic_lie(shot, pitch_deg=0, geometry_source="synthetic")
    assert result["value"] == pytest.approx(63.0)
    assert result["diagnostics"]["contact_extrapolation_ratio"] == pytest.approx(0.5)
    stamps = list(shot.frame_timestamps_ns)
    for index in range(14, len(stamps)):
        stamps[index] += 30_000_000
    refused = dl.estimate_dynamic_lie(
        replace(shot, frame_timestamps_ns=tuple(stamps)), pitch_deg=0, geometry_source="synthetic"
    )
    assert refused["status"] == "not_measured"


def test_zero_measured_sigma_has_zero_timing_budget(capture):
    frames, ball = capture
    shot = prepare(frames, ball, contact_instant=measured(sigma_ms=0, fraction_sigma=0))
    result = place(shot)
    assert result.status == "ok", result.reason
    assert result.diagnostics["contact_sigma_ms"] == 0
    assert result.diagnostics["offset_uncertainty_budget_mm"]["contact_timing_mm"] == 0


def test_independent_renderer_recovers_known_strike_with_dropped_frame():
    starts = np.arange(22) * 4.0
    starts[15:] += 4.0
    exposures = np.full(22, 0.4)
    exposures[15] = 0.8
    contact = 58.25
    frames, ball = render(
        strike_u=8,
        strike_v=-11,
        frame_starts_ms=starts,
        frame_exposures_ms=exposures,
        contact_time_ms=contact,
    )
    centres = starts + exposures / 2
    fraction = (contact - centres[14]) / (centres[15] - centres[14])
    shot = prepare(
        frames,
        ball,
        frame_timestamps_ns=tuple(10**18 + int(t * 1e6) for t in starts),
        frame_exposure_us=exposures * 1000,
        contact_instant=measured(fraction=fraction),
    )
    result = place(shot)
    assert result.status == "ok", result.reason
    assert result.impact_offset_mm == pytest.approx(8, abs=0.7)
    assert result.impact_height_mm == pytest.approx(-11, abs=0.7)
    assert result.diagnostics["bracket_duration_ms"] == pytest.approx(8.2)
    assert result.diagnostics["contact_time_ms"] == pytest.approx(contact)


def test_dynamic_lie_invalid_fps_does_not_divide(capture):
    shot = timed(capture)
    mask = np.ones(shot.frames.shape[1:], dtype=bool)
    shot = replace(shot, fps=0, masks=il.MaskReport({13: mask, 14: mask}, {}, {}))
    assert (
        dl.estimate_dynamic_lie(shot, pitch_deg=0, geometry_source="synthetic")["status"]
        == "not_measured"
    )


def test_trigger_frame_reference_is_bounded(capture, tmp_path):
    shot = timed(capture)
    clip = session.Clip(
        "test", tmp_path, "test", fps=shot.fps, trigger_index=len(shot.frames), prepared=shot
    )
    location = il.ImpactLocation("ok", "ok", contact_time_frames=14.5)
    row = session.result_row(clip, location, None)
    assert row["contact_minus_trigger_ms"] is None
    assert row["contact_minus_trigger_reason"] == "trigger_frame_index_out_of_bounds"
    clip.trigger_index = 15
    row = session.result_row(clip, location, None)
    assert row["contact_minus_trigger_ms"] == pytest.approx(
        shot.contact_ms() - shot.frame_time_ms(15)
    )
    assert row["contact_minus_trigger_basis"] == "model_contact_minus_trigger_frame_centre"


def test_malformed_archive_clock_without_fps_is_explicitly_refused(tmp_path):
    root = write_session(tmp_path)
    clip = session.find_clips(root)[0]
    with np.load(clip.path / "frames.npz") as archive:
        data = {key: archive[key] for key in archive.files}
    data["sensor_timestamp_ns"] = np.full(len(data["frames"]), "bad")
    np.savez(clip.path / "frames.npz", **data)
    (clip.path / "metadata.json").write_text("{}", encoding="utf-8")
    runs = {clip.run_dir: session.read_run(clip.run_dir)}
    session.prepare_clip(clip, runs, {}, session.Options())
    assert clip.prepared is None
    assert clip.error == "invalid_frame_timestamps_ns"


def test_variable_exposure_end_basis_sigma_uses_selected_interval(capture):
    exposures = [400.0] * len(capture[0])
    exposures[15] = 1200.0
    shot = timed(capture, frame_exposure_us=exposures, contact_instant=measured(time_basis=None))
    assert shot.contact_ms(1) - shot.contact_ms(0) == pytest.approx(8.8)
    assert shot.contact_fraction_sigma == pytest.approx(0.8 / 8.8)
    result = place(replace(shot, contact_fraction_sigma=0.2))
    assert result.diagnostics["bracket_duration_ms"] == pytest.approx(8.4)
    assert result.diagnostics["contact_sigma_ms"] == pytest.approx(1.76)
