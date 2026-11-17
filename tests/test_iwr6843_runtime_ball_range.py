"""The IWR runtime ranges each shot before anything uses the range.

Each shot's own capture gives its launch point; that range, or the camera prior
labelled, is what LCMF, the impact anchor and the club gate use for that shot.
"""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from openflight.iwr6843 import launch_range as lr
from openflight.iwr6843.calibration import Calibration
from openflight.iwr6843.runtime import IWR6843Runtime


class FakeCapture:
    valid = True
    raw = b"x" * 32
    path = None
    error = None
    trigger_timestamp = 1.0
    dump_duration_s = 5.3
    sequence = 1


class FakeMonitor:
    def capture_for_shot(self, _ts, timeout_s):
        del timeout_s
        return FakeCapture()

    def stop(self):
        pass


PRIOR = lr.LaunchRangePrior(range_m=2.11, uncertainty_m=0.42, source="camera_size_coarse")
MISSING = lr.LaunchRangeEstimate(status="not_measured", reason="no ball track after impact")
SHOT = {"impact_timestamp": 1.0, "ball_speed_mph": 100.0, "club": "7i", "club_speed_mph": 74.0}


def _runtime(*, tee_range_m=None, prior=PRIOR):
    calibration = Calibration.identity()
    calibration.tee_range_m = tee_range_m
    return IWR6843Runtime(
        capture_monitor=FakeMonitor(),
        calibration=calibration,
        net_range_m=4.6,
        range_prior=prior,
    )


def _measured(range_m=2.08, uncertainty_m=0.03):
    return lr.LaunchRangeEstimate(
        status="measured",
        reason=None,
        method="club_ball_intersection",
        range_m=range_m,
        uncertainty_m=uncertainty_m,
    )


@pytest.fixture
def seen():
    calls = {}

    def fake_process(raw, calibration, **kwargs):
        calls["calibration"] = calibration
        calls["kwargs"] = kwargs
        return SimpleNamespace(accepted=True), None

    with (
        patch(
            "openflight.iwr6843.runtime.prepare_lcmf_capture",
            return_value=SimpleNamespace(vertical="vertical"),
        ),
        patch("openflight.iwr6843.runtime.process_raw_capture", side_effect=fake_process),
    ):
        yield calls


def test_a_measured_launch_point_is_the_range_every_estimator_uses(seen):
    with patch(
        "openflight.iwr6843.runtime.estimate_launch_range", return_value=_measured()
    ) as estimate:
        result = _runtime().process_shot(**SHOT)

    assert estimate.call_args.kwargs["prior"] == PRIOR
    assert estimate.call_args.kwargs["ball_speed_mph"] == 100.0
    assert seen["calibration"].tee_range_m == 2.08
    assert seen["calibration"].tee_range_uncertainty_m == 0.03
    assert result.ball_range.source == "iwr_post_impact"
    assert result.ball_range.label == "measured"
    assert result.launch_range.method == "club_ball_intersection"


def test_without_a_launch_point_the_camera_prior_stands_in_labelled(seen):
    with patch("openflight.iwr6843.runtime.estimate_launch_range", return_value=MISSING):
        result = _runtime().process_shot(**SHOT)

    assert seen["calibration"].tee_range_m == 2.11
    assert seen["calibration"].tee_range_uncertainty_m == 0.42
    assert result.ball_range.source == "camera_prior"
    assert result.ball_range.label == "estimated"


def test_a_shot_s_own_resting_ball_look_is_its_prior(seen):
    own = lr.LaunchRangePrior(range_m=1.95, uncertainty_m=0.39, source="camera_ball_at_address")
    with patch(
        "openflight.iwr6843.runtime.estimate_launch_range", return_value=MISSING
    ) as estimate:
        result = _runtime().process_shot(**SHOT, range_prior=own)

    assert estimate.call_args.kwargs["prior"] == own
    assert result.ball_range.range_m == 1.95


def test_without_either_the_range_dependent_estimators_are_withheld():
    with (
        patch(
            "openflight.iwr6843.runtime.prepare_lcmf_capture",
            return_value=SimpleNamespace(vertical="vertical"),
        ),
        patch("openflight.iwr6843.runtime.estimate_launch_range", return_value=MISSING),
        patch("openflight.iwr6843.runtime.process_raw_capture") as process,
    ):
        result = _runtime(prior=None).process_shot(**SHOT)

    process.assert_not_called()
    assert result.capture is not None and result.capture.valid
    assert result.measurement is None
    assert result.club_path is None
    assert result.withheld_reason == "tee_range_unresolved"
    assert result.ball_range.range_m is None
    assert result.ball_range.label == "not_measured"
    assert "no ball track after impact" in result.ball_range.reason


def test_a_failing_estimator_never_loses_the_shot(seen):
    with patch(
        "openflight.iwr6843.runtime.estimate_launch_range", side_effect=ValueError("bad dump")
    ):
        result = _runtime().process_shot(**SHOT)

    assert result.launch_range.status == "not_measured"
    assert "bad dump" in result.launch_range.reason
    assert result.ball_range.source == "camera_prior"


def test_a_configured_range_is_kept_and_the_launch_point_is_still_recorded(seen):
    with patch("openflight.iwr6843.runtime.estimate_launch_range", return_value=_measured()):
        result = _runtime(tee_range_m=1.372, prior=None).process_shot(**SHOT)

    # a bench run given --iwr6843-tee-m keeps it; the launch point is recorded beside it
    assert seen["calibration"].tee_range_m == 1.372
    assert result.ball_range.source == "configured_tee"
    assert result.launch_range.range_m == 2.08


def test_the_replay_snapshot_records_the_prior():
    snapshot = _runtime().replay_config_snapshot(ball_speed_mph=100.0, range_prior=PRIOR)

    assert snapshot["range_prior"] == PRIOR.to_dict()
    assert snapshot["per_shot_inputs"]["range_prior"] == PRIOR.to_dict()


@pytest.mark.parametrize(
    "source", ["calibration", "radar_config", "ball_at_address", "ball_reference"]
)
@pytest.mark.parametrize("mutate_snapshot", [False, True])
def test_replay_snapshot_detaches_nested_producer_and_caller_inputs(source, mutate_snapshot):
    runtime = _runtime()
    calibration = {"effective": {"radar_height_m": 0.12, "antenna_layout": [0.01, 0.02]}}
    radar_config = {"commands": {"values": ["profileCfg", "frameCfg"]}}
    ball_at_address = {"ball_px": {"values": [320.0, 200.0]}}
    ball_reference = {"candidate": {"values": ["own_clip", "accepted"]}}
    runtime.calibration_provenance = calibration
    runtime.radar_config_provenance = radar_config
    snapshot = runtime.replay_config_snapshot(
        ball_speed_mph=100.0,
        range_prior=PRIOR,
        ball_at_address=ball_at_address,
        ball_reference=ball_reference,
    )
    frozen = json.dumps(snapshot, sort_keys=True)
    payload = {key: value for key, value in snapshot.items() if key != "sha256"}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    assert snapshot["sha256"] == hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    originals = {
        "calibration": calibration["effective"]["antenna_layout"],
        "radar_config": radar_config["commands"]["values"],
        "ball_at_address": ball_at_address["ball_px"]["values"],
        "ball_reference": ball_reference["candidate"]["values"],
    }
    copies = {
        "calibration": snapshot["calibration"]["effective"]["antenna_layout"],
        "radar_config": snapshot["radar_config"]["commands"]["values"],
        "ball_at_address": snapshot["per_shot_inputs"]["ball_at_address"]["ball_px"]["values"],
        "ball_reference": snapshot["per_shot_inputs"]["ball_reference"]["candidate"]["values"],
    }
    if mutate_snapshot:
        original = list(originals[source])
        copies[source].append("changed after snapshot")
        assert originals[source] == original
    else:
        originals[source].append("changed after snapshot")
        assert json.dumps(snapshot, sort_keys=True) == frozen


def test_a_rejected_reference_cannot_restore_the_session_prior(seen):
    with patch(
        "openflight.iwr6843.runtime.estimate_launch_range", return_value=MISSING
    ) as estimate:
        result = _runtime().process_shot(
            **SHOT, range_prior=PRIOR, range_prior_rejection="ball reference conflicts with clip"
        )

    assert estimate.call_args.kwargs["prior"] is None
    assert "calibration" not in seen
    assert result.measurement is None
    assert result.ball_range.range_m is None
    assert "ball reference conflicts with clip" in result.ball_range.reason


def test_a_rejected_prior_does_not_discard_the_iwr_launch_point(seen):
    with patch(
        "openflight.iwr6843.runtime.estimate_launch_range", return_value=_measured()
    ) as estimate:
        result = _runtime().process_shot(**SHOT, range_prior_rejection="reference conflict")

    assert estimate.call_args.kwargs["prior"] is None
    assert seen["calibration"].tee_range_m == 2.08
    assert result.ball_range.source == "iwr_post_impact"


def test_the_replay_snapshot_preserves_prior_rejection():
    snapshot = _runtime().replay_config_snapshot(
        range_prior=PRIOR, range_prior_rejection="reference conflict"
    )

    assert snapshot["range_prior"] == PRIOR.to_dict()
    assert snapshot["per_shot_inputs"]["range_prior"] is None
    assert snapshot["per_shot_inputs"]["range_prior_rejection"] == "reference conflict"


def test_a_snapshot_replay_cannot_resurrect_the_rejected_default_prior(seen):
    import json

    snapshot = json.loads(
        json.dumps(
            _runtime().replay_config_snapshot(
                **{key: value for key, value in SHOT.items() if key != "impact_timestamp"},
                range_prior_rejection="reference conflict",
            )
        )
    )
    inputs = snapshot["per_shot_inputs"]
    restored = _runtime(prior=lr.LaunchRangePrior(**snapshot["range_prior"]))
    with patch(
        "openflight.iwr6843.runtime.estimate_launch_range", return_value=MISSING
    ) as estimate:
        result = restored.process_shot(
            **SHOT,
            range_prior=inputs["range_prior"],
            range_prior_rejection=inputs["range_prior_rejection"],
        )

    assert estimate.call_args.kwargs["prior"] is None
    assert result.measurement is None
    assert "calibration" not in seen


def test_rejecting_a_prior_keeps_an_explicit_configured_range(seen):
    with patch("openflight.iwr6843.runtime.estimate_launch_range", return_value=MISSING):
        result = _runtime(tee_range_m=1.372).process_shot(
            **SHOT, range_prior_rejection="reference conflict"
        )

    assert seen["calibration"].tee_range_m == 1.372
    assert result.ball_range.source == "configured_tee"


FAR_LOOK = lr.LaunchRangePrior(range_m=3.40, uncertainty_m=0.68, source="camera_ball_at_address")


def test_a_per_shot_prior_far_from_the_setup_prior_gives_way_to_it(seen):
    # 3.40 m is 1.29 m from the setup's 2.11 +/- 0.42 m: beyond 2 x 0.42 m
    with patch(
        "openflight.iwr6843.runtime.estimate_launch_range", return_value=MISSING
    ) as estimate:
        result = _runtime().process_shot(**SHOT, range_prior=FAR_LOOK)

    assert estimate.call_args.kwargs["prior"] == PRIOR
    assert seen["calibration"].tee_range_m == 2.11
    assert result.ball_range.range_m == 2.11
    assert result.ball_range.source == "camera_prior"
    assert "3.40" in result.ball_range.reason and "2.11" in result.ball_range.reason


def test_a_refused_per_shot_prior_never_vetoes_the_iwr_launch_point(seen):
    with patch(
        "openflight.iwr6843.runtime.estimate_launch_range", return_value=_measured()
    ) as estimate:
        result = _runtime().process_shot(**SHOT, range_prior=FAR_LOOK)

    assert estimate.call_args.kwargs["prior"] == PRIOR
    assert result.ball_range.source == "iwr_post_impact"
    assert result.ball_range.range_m == 2.08


def test_the_replay_snapshot_records_the_prior_used_and_why_the_look_was_refused():
    snapshot = _runtime().replay_config_snapshot(ball_speed_mph=100.0, range_prior=FAR_LOOK)

    inputs = snapshot["per_shot_inputs"]
    assert inputs["range_prior"] == PRIOR.to_dict()
    assert inputs["range_prior_choice"]["rejection"] == lr.PER_SHOT_PRIOR_DISAGREES
    assert inputs["range_prior_choice"]["per_shot"] == FAR_LOOK.to_dict()


# --- the camera's located tee is the LCMF's tee range (C8a) --------------------------------

LOCATED = lr.LaunchRangePrior(range_m=1.81, uncertainty_m=0.03, source="camera_resting_ball")


def test_the_located_tee_is_chosen_over_a_disagreeing_setup_prior():
    choice = lr.choose_range_prior(LOCATED, lr.LaunchRangePrior(2.6, 0.2, "camera_size_coarse"))

    assert choice.prior == LOCATED
    assert choice.chosen == "per_shot"
    assert choice.rejection is None


def test_the_lcmf_takes_the_located_tee_even_when_the_iwr_measured_another_range(seen):
    with patch(
        "openflight.iwr6843.runtime.estimate_launch_range", return_value=_measured(range_m=2.12)
    ) as estimate:
        result = _runtime().process_shot(**SHOT, range_prior=LOCATED)

    # the IWR still searches with the located tee as its anchor, and is recorded
    assert estimate.call_args.kwargs["prior"] == LOCATED
    assert result.launch_range.range_m == 2.12
    # but the range every estimator uses is the camera's
    assert seen["calibration"].tee_range_m == 1.81
    assert seen["calibration"].tee_range_uncertainty_m == 0.03
    assert result.ball_range.source == "camera_resting_ball"


# --- a shot's own heights: the fit takes the calibration the shot brings (17 Nov) ----------
# Each shot's ball is located from that shot alone, so its radar and ball heights travel
# with the shot; the session's calibration is never rewritten by a shot.


def _own_calibration(runtime, *, radar_m, depth_m):
    from dataclasses import replace

    session = runtime.calibration
    return replace(
        session,
        meta={**session.meta, "radar_height_m": radar_m},
        tee_ball_height_m=0.02135,
        reflecting_plane_depth_m=depth_m,
    )


def _session_runtime():
    runtime = _runtime()
    runtime.calibration.meta["radar_height_m"] = 0.0503
    runtime.calibration.tee_ball_height_m = 0.02135
    return runtime


def test_the_fit_uses_the_calibration_a_shot_brings(seen):
    runtime = _session_runtime()
    own = _own_calibration(runtime, radar_m=0.0249, depth_m=0.0254)

    with patch("openflight.iwr6843.runtime.estimate_launch_range", return_value=_measured()):
        runtime.process_shot(**SHOT, calibration=own)

    used = seen["calibration"]
    assert used.radar_height_m == pytest.approx(0.0249)
    assert used.reflecting_plane_depth_m == pytest.approx(0.0254)
    # the shot's own range is still the one every estimator uses
    assert used.tee_range_m == 2.08


def test_a_shot_s_calibration_never_rewrites_the_session_s(seen):
    runtime = _session_runtime()
    session = runtime.calibration
    own = _own_calibration(runtime, radar_m=0.0249, depth_m=0.0254)

    with patch("openflight.iwr6843.runtime.estimate_launch_range", return_value=_measured()):
        runtime.process_shot(**SHOT, calibration=own)

    assert runtime.calibration is session
    assert runtime.calibration.radar_height_m == pytest.approx(0.0503)
    assert runtime.calibration.reflecting_plane_depth_m == 0.0
    assert runtime.calibration.tee_range_m is None


def test_a_shot_s_tilt_and_roll_turn_the_calibration_it_brings(seen):
    import math

    runtime = _session_runtime()
    own = _own_calibration(runtime, radar_m=0.0249, depth_m=0.0254)

    with patch("openflight.iwr6843.runtime.estimate_launch_range", return_value=_measured()):
        runtime.process_shot(**SHOT, calibration=own, tilt_deg=9.5, roll_deg=-0.4)

    used = seen["calibration"]
    assert used.tilt_rad == pytest.approx(math.radians(9.5))
    assert used.roll_rad == pytest.approx(math.radians(-0.4))
    assert used.radar_height_m == pytest.approx(0.0249)


def test_without_a_calibration_of_its_own_a_shot_takes_the_session_s(seen):
    runtime = _session_runtime()

    with patch("openflight.iwr6843.runtime.estimate_launch_range", return_value=_measured()):
        runtime.process_shot(**SHOT)

    assert seen["calibration"].radar_height_m == pytest.approx(0.0503)
    assert seen["calibration"].reflecting_plane_depth_m == 0.0
