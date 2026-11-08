"""Synthetic known-answer signals through real processors; no physical sync proof."""

from dataclasses import replace

import numpy as np
import pytest

from tests import test_saved_fusion_publication as saved


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    yield from saved.pipeline.__wrapped__(tmp_path, monkeypatch)


def archive(path):
    with np.load(path, allow_pickle=False) as arrays:
        return {name: arrays[name].copy() for name in arrays.files}


def replay(pipeline, number):
    pipeline.capture(number, same_signal=True)
    saved.wait_pipeline()
    final = pipeline.received()[-1]["shot"]
    return final, saved.assert_metrics(final)


@pytest.mark.parametrize("transport", ["iwr_completion", "ops_delivery", "camera_callbacks"])
def test_same_signal_publishes_same_37_metrics_despite_transport_receipts(
    pipeline, monkeypatch, transport
):
    path = pipeline.cameras[2].path / "frames.npz"
    original = archive(path)
    # This fixture explicitly supplies a trigger in the SAME simulated sensor
    # clock; changing callback times below is not changing that physical anchor.
    original["trigger_boottime_ns"] = original["trigger_host_timestamp_ns"].copy()
    np.savez(path, **original)
    np.savez(pipeline.cameras[1].path / "frames.npz", **original)
    assert pipeline.radars[1].raw == pipeline.radars[2].raw
    first, before = replay(pipeline, 1)
    if transport == "iwr_completion":
        capture = pipeline.radars[2]
        pipeline.radars[2] = replace(
            capture,
            completed_timestamp=capture.completed_timestamp + 0.75,
            dump_duration_s=capture.dump_duration_s + 0.75,
        )
    elif transport == "ops_delivery":
        construct = saved.IQCapture

        def received_later(**kwargs):
            return construct(**{**kwargs, "timestamp": kwargs["timestamp"] + 0.4})

        monkeypatch.setattr(saved, "IQCapture", received_later)
    else:
        delayed = {name: value.copy() for name, value in original.items()}
        delayed["host_timestamp_ns"] += 25_000_000
        np.savez(path, **delayed)
    second, after = replay(pipeline, 2)
    assert first["shot_number"] != second["shot_number"]
    assert after == before
    assert (
        second["camera_fusion_processing"]["ball_estimate"]["n_points"]
        == first["camera_fusion_processing"]["ball_estimate"]["n_points"]
    )
    retained = archive(path)
    assert np.array_equal(retained["frames"], original["frames"])
    assert np.array_equal(retained["sensor_timestamp_ns"], original["sensor_timestamp_ns"])


def test_missing_visual_flight_support_preserves_owned_ball_speed_and_refuses_camera(pipeline):
    path = pipeline.cameras[2].path / "frames.npz"
    original = archive(path)
    first, _ = replay(pipeline, 1)
    count = len(original["frames"])
    keep = int(original["pre_trigger_count"])
    truncated = {
        name: value[:keep] if value.ndim and len(value) == count else value
        for name, value in original.items()
    }
    np.savez(path, **truncated)
    final, metrics = replay(pipeline, 2)
    assert metrics["ball_speed"]["value"] == first["metrics"]["ball_speed"]["value"]
    estimate = final["camera_fusion_processing"]["ball_estimate"]
    assert estimate["status"] != "accepted"
    assert estimate["n_points"] < first["camera_fusion_processing"]["ball_estimate"]["n_points"]
    assert metrics["club_path"]["status"] == "not_measured"
    assert metrics["club_path"]["reason"]
    assert metrics["impact_offset"]["status"] == "not_measured"
