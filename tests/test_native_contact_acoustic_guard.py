"""A native save edge must not be compared as acoustic contact."""

import numpy as np
import pytest

from openflight.camera import fusion_processing as fusion
from openflight.camera.ball_flight import CameraBallEstimate
from openflight.camera.club_delivery import ChainedDelivery
from tests.test_camera_fusion_processing import _archive, _context_kwargs


@pytest.mark.parametrize(
    "source", ["ops_speed_trigger", "ops_requested_capture", "sound_gate", None]
)
def test_acoustic_contact_comparison_uses_only_acoustic_capture_sources(monkeypatch, source):
    calls = []
    actual_check = fusion.acoustic_cross_check

    def checked(*args, **kwargs):
        calls.append((args, kwargs))
        return actual_check(*args, **kwargs)

    monkeypatch.setattr(fusion, "acoustic_cross_check", checked)
    monkeypatch.setattr(
        fusion, "estimate_camera_ball_flight", lambda *_a, **_k: CameraBallEstimate("rejected_test")
    )
    monkeypatch.setattr(
        fusion, "estimate_chained_delivery", lambda *_a, **_k: ChainedDelivery("rejected_test")
    )
    monkeypatch.setattr(
        fusion,
        "run_ball_fallback",
        lambda *_a, **_k: dict(
            status="accepted",
            contact=dict(
                status="measured", sensor_ns=110_000_000, sigma_ms=0.1, exposure_centre_offset_ns=0
            ),
            camera=dict(ball_lfu_m=[0.0, 1.0, 0.0], origin_lfu_m=[0.0, 0.0, 0.0]),
        ),
    )
    context = fusion.build_context(
        **_context_kwargs(),
        camera_fallback={},
        gate_latency_ns=1000.0,
        sound_timing={"mic_camera_ruf_m": [0.0, 0.0, 0.0]},
    )
    archive = {**_archive(), "trigger_boottime_ns": np.asarray(150_000_000)}
    if source is not None:
        archive["trigger_source"] = np.str_(source)
    result = fusion.process_camera_fusion(context, archive)
    contact = result["ball_fallback"]["contact"]
    if source not in (None, "sound_gate"):
        assert not calls
        assert contact["acoustic"]["status"] == "not_measured"
        assert contact.get("label") != "disagrees_with_acoustic"
        assert contact.get("acoustic", {}).get("agrees_within_3_sigma") is not True
    else:
        assert len(calls) == 1
        assert contact["label"] == "disagrees_with_acoustic"
