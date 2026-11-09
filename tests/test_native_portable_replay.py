"""Native rejected records retain their decisions while raw signals replay afresh."""

import copy
import json

import pytest

from openflight.full_shot_replay import replay_full_shot
from scripts.analysis import analyze_tester_session as runner, replay_raw_fusion
from tests.test_full_shot_replay import prepared_signals


def candidate_signals(tmp_path):
    root, session = prepared_signals(tmp_path)
    events = [json.loads(line) for line in session.read_text().splitlines()]
    published = next(event for event in events if event["type"] == "shot_detected")
    published["ball_speed_mph"] = -987654
    published["shot_number"] = 1
    decision = {"accepted": False, "status": "unconfirmed", "reason": "no departure"}
    candidate = {
        "type": "capture_candidate",
        "session_uuid": events[0]["session_uuid"],
        "shot_number": 1,
        "candidate": {key: value for key, value in published.items() if key != "type"},
        "strike_corroboration": decision,
        "candidate_evidence": {"native": "retained"},
        "late_evidence_retained": False,
    }
    events[events.index(published)] = candidate
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    return root, session, events, candidate


def test_unconfirmed_native_candidate_recomputes_poisoned_metrics_without_publication(tmp_path):
    root, session, _, candidate = candidate_signals(tmp_path)
    before = session.read_bytes()
    report = replay_raw_fusion.replay(runner._replay_args(session, 1, root))
    fresh = report["stages"]["full_shot"]
    assert fresh["metrics"]["ball_speed"]["value"] == pytest.approx(100.7, abs=0.3)
    assert fresh["metrics"]["launch_vertical"]["value"] == pytest.approx(18, abs=1)
    assert fresh["source_published"] is False
    assert fresh["source_disposition"] == "capture_candidate"
    assert fresh["source_strike_corroboration"] == candidate["strike_corroboration"]
    assert session.read_bytes() == before


def test_late_candidate_is_evidence_not_replacement_for_terminal_decision(tmp_path):
    root, session, events, candidate = candidate_signals(tmp_path)
    late = copy.deepcopy(candidate)
    late["late_evidence_retained"] = True
    late["strike_corroboration"] = {"accepted": True, "status": "confirmed"}
    late["candidate"]["handed"] = "LH"
    events.append(late)
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    fresh = replay_raw_fusion.replay(runner._replay_args(session, 1, root))["stages"]["full_shot"]
    assert fresh["source_strike_corroboration"] == candidate["strike_corroboration"]
    assert fresh["source_published"] is False
    assert fresh["replay_inputs"]["handed"] == "RH"


@pytest.mark.parametrize(
    "field,value", [("shot_number", 2), ("shot_number", True), ("session_uuid", "other")]
)
def test_nested_candidate_identity_mismatch_is_refused(tmp_path, field, value):
    _, _, events, candidate = candidate_signals(tmp_path)
    candidate["candidate"][field] = value
    with pytest.raises(ValueError, match="candidate.*identity"):
        replay_full_shot(
            events, number=1, session_dir=tmp_path, ops_stage={}, sample_rate=None, club=None
        )


def test_malformed_candidate_context_is_explicitly_refused(tmp_path):
    _, _, events, candidate = candidate_signals(tmp_path)
    candidate["candidate"]["camera_fusion_context"] = "not a mapping"
    with pytest.raises(ValueError, match="candidate.*context"):
        replay_full_shot(
            events, number=1, session_dir=tmp_path, ops_stage={}, sample_rate=None, club=None
        )


def test_candidate_without_ops_is_explicitly_partial_not_saved_values(tmp_path):
    _, _, events, candidate = candidate_signals(tmp_path)
    fresh = replay_full_shot(
        events, number=1, session_dir=tmp_path, ops_stage={}, sample_rate=None, club=None
    )
    assert all(record["value"] is None for record in fresh["metrics"].values())
    assert fresh["source_published"] is False
    assert fresh["source_strike_corroboration"] == candidate["strike_corroboration"]


def test_competing_terminal_candidates_refused(tmp_path):
    _, _, events, candidate = candidate_signals(tmp_path)
    events.append(copy.deepcopy(candidate))
    with pytest.raises(ValueError, match="ambiguous.*candidate"):
        replay_full_shot(
            events, number=1, session_dir=tmp_path, ops_stage={}, sample_rate=None, club=None
        )
