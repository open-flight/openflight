"""Generated image acquisition, default-off invariance and opt-in consumers."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pytest
from test_camera_impact_placement import (
    EXPOSURE_MS,
    FPS,
    place,
    prepare,
    render,
    renderer_contact as renderer_contact,
    write_session,
)

from openflight.camera import impact_multiframe as mf, impact_placement as ip


def test_changed_post_motion_is_acquired_without_changing_baseline(monkeypatch):
    frames, ball = render(strike_u=7, strike_v=-11, post_in_plane_factor=0.45)
    shot = prepare(
        frames,
        ball,
        frame_timestamps_ns=tuple(1_000_000_000 + round(i * 1e9 / FPS) for i in range(len(frames))),
        frame_exposure_us=(EXPOSURE_MS * 1000,) * len(frames),
    )
    baseline = place(shot)
    candidate = place(shot, multiframe_comparison=True)
    diagnostic = candidate.diagnostics["multiframe_comparison"]
    assert diagnostic["status"] == "conditional_model_comparison", diagnostic
    regression = diagnostic["regression"]
    pre, post = regression["pre_slope_mm_per_ms"][0], regression["post_slope_mm_per_ms"][0]
    assert pre < 0 and post < 0
    assert 0.2 < post / pre < 0.7
    before, after = baseline.as_dict(), candidate.as_dict()
    after["diagnostics"].pop("multiframe_comparison")
    assert after == before
    json.dumps(diagnostic, allow_nan=False)

    def fail(*_args):
        raise RuntimeError("diagnostic failure")

    monkeypatch.setattr(mf, "compare", fail)
    refused = place(shot, multiframe_comparison=True).as_dict()
    assert (
        refused["diagnostics"].pop("multiframe_comparison")["reason"]
        == "comparison_failed_RuntimeError"
    )
    assert refused == before
    assert place(shot).as_dict() == before


def test_session_consumer_is_default_off_and_reaches_comparison(tmp_path, monkeypatch):
    root = write_session(tmp_path)
    calls = []

    def compare(*_args):
        calls.append(True)
        return {"status": "sentinel_comparison"}

    monkeypatch.setattr(mf, "compare", compare)
    baseline = ip.analyse_session(root)
    assert not calls
    report = ip.analyse_session(root, multiframe_comparison=True)
    assert calls == [True]
    assert report["rows"] == baseline["rows"]
    assert "sentinel_comparison" in json.dumps(report, allow_nan=False)


def test_live_consumer_and_developer_flag(tmp_path, monkeypatch):
    import argparse

    from test_impact_live import Session

    from openflight.camera import impact_live as live

    calls = []

    def compare(*_args):
        calls.append(True)
        return {"status": "sentinel_comparison"}

    monkeypatch.setattr(mf, "compare", compare)
    job = Session(tmp_path).job()
    baseline = live.LiveAnalyser().analyse(job)
    assert not calls
    candidate = live.LiveAnalyser(multiframe_comparison=True).analyse(job)
    assert calls == [True]
    assert "sentinel_comparison" in json.dumps(candidate, allow_nan=False)
    for key in (
        "status",
        "impact_offset_mm",
        "impact_height_mm",
        "impact_offset_sigma_mm",
        "impact_height_sigma_mm",
    ):
        assert candidate.get(key) == baseline.get(key)
    feature = live.ImpactLiveExtension()
    parser = argparse.ArgumentParser()
    feature.add_arguments(parser)
    feature.configure(parser.parse_args(["--impact-multiframe-comparison"]), parser)
    assert feature.multiframe_comparison is True


def test_analysis_cli_forwards_opt_in(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[1] / "scripts" / "analysis" / "impact_location.py"
    spec = importlib.util.spec_from_file_location("multiframe_cli", path)
    cli = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cli)
    calls = []
    monkeypatch.setattr(cli.session, "resolve_root", lambda *_args: tmp_path)

    def analyse(*_args, **kwargs):
        calls.append(kwargs)
        return {"rows": []}

    monkeypatch.setattr(cli.placement, "analyse_session", analyse)
    assert (
        cli.main(
            [
                str(tmp_path),
                "--out",
                str(tmp_path / "out"),
                "--placement",
                "--multiframe-comparison",
            ]
        )
        == 1
    )
    assert calls[0]["multiframe_comparison"] is True


@pytest.mark.parametrize("enabled", [False, True])
def test_extension_passes_opt_in_to_actual_worker_settings(monkeypatch, enabled):
    import argparse

    from openflight.camera import impact_live as live

    settings = []
    monkeypatch.setattr(live, "ProcessRunner", lambda _callback, *, settings: captured(settings))

    def captured(value):
        settings.append(value)

    extension = live.ImpactLiveExtension()
    parser = argparse.ArgumentParser()
    extension.add_arguments(parser)
    args = parser.parse_args(["--impact-multiframe-comparison"] if enabled else [])
    extension.configure(args, parser)
    extension.dispatcher._runner_factory(lambda _result: None)
    assert settings[0]["multiframe_comparison"] is enabled


@pytest.mark.parametrize("value", [1, "true", None, np.bool_(True)])
def test_session_clip_boolean_is_strict(value):
    with pytest.raises(ValueError, match="multiframe_comparison must be boolean"):
        ip.analyse_session(None, multiframe_comparison=value)
    with pytest.raises(ValueError, match="multiframe_comparison must be boolean"):
        ip.place_clip(None, None, None, multiframe_comparison=value)
