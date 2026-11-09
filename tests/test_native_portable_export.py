"""Native attempt namespaces survive export without becoming accepted training rows."""

import hashlib
import json
import shutil

import pytest

from scripts.analysis import export_session, replay_raw_fusion
from tests.test_full_shot_replay import prepared_signals
from tests.test_native_portable_replay import candidate_signals


def native_signals(tmp_path, *, candidate=False):
    if candidate:
        root, session, events, _ = candidate_signals(tmp_path)
    else:
        root, session = prepared_signals(tmp_path)
        events = [json.loads(line) for line in session.read_text().splitlines()]
    source = session.parent
    events[0]["config"]["native_sensor_timing"] = {"enabled": True}
    event = next(event for event in events if event["type"] == "iwr6843_capture")
    raw = next(source.rglob("*.l3dump")).read_bytes()
    folder = source / "native-sync" / "run-identity" / "attempt-001"
    folder.mkdir(parents=True)
    (folder / "iwr-dump.bin").write_bytes(raw)
    result = {
        "status": "captured_unqualified",
        "iwr_shot_id": 11,
        "iwr_generation": 7,
        "iwr_trigger_observation": {"expected_shot_id": 11, "expected_generation": 7},
        "iwr_raw": {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()},
    }
    (folder / "RESULT.json").write_text(json.dumps(result))
    (folder / "iwr-held.json").write_text(json.dumps({"record": {"shot_id": 11, "generation": 7}}))
    association = {
        "event_id": "own-event",
        "arm_id": "own-arm",
        "host_boot": "own-boot",
        "iwr_shot_id": 11,
        "iwr_generation": 7,
    }
    (folder / "fusion-association.json").write_text(json.dumps(association))
    for record in events:
        if record["type"] in ("shot_detected", "capture_candidate"):
            payload = record.get("candidate", record)
            payload["native_sensor_timing"] = association
    event["capture_path"] = (
        "/unavailable/pi/run/" + (folder / "iwr-dump.bin").relative_to(source).as_posix()
    )
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    return root, source, session, folder, events


def test_native_bins_export_by_attempt_path_not_shared_basename(tmp_path):
    _, source, _, folder, _ = native_signals(tmp_path)
    other = folder.parent / "attempt-002"
    other.mkdir()
    (other / "iwr-dump.bin").write_bytes(b"not attempt one")
    report = export_session.export_session(source, tmp_path / "export")
    assert report.included == [1]
    assert (report.out / "shots/shot_001_unknown/capture.l3dump").read_bytes() == (
        folder / "iwr-dump.bin"
    ).read_bytes()


@pytest.mark.parametrize("loss", [None, "rolling_buffer_capture", "camera_capture"])
def test_rejected_and_noevent_attempts_relocate_with_all_raw_evidence(tmp_path, loss):
    root, source, session, folder, events = native_signals(tmp_path, candidate=True)
    if loss:
        events = [event for event in events if event["type"] != loss]
        if loss == "camera_capture":
            next(event for event in events if event["type"] == "capture_candidate")["candidate"][
                "camera_fusion_context"
            ] = {
                "schema": "camera_fusion_context",
                "version": 1,
                "available": False,
                "reason": "camera capture unavailable",
            }
        session.write_text("".join(json.dumps(event) + "\n" for event in events))
    noevent = folder.parent / "attempt-002"
    noevent.mkdir()
    (noevent / "RESULT.json").write_text('{"status":"timeout"}')
    (noevent / "iwr-dump.partial.bin").write_bytes(b"partial original bytes")
    (noevent / "journal.jsonl").write_text('{"state":"timed_out"}\n')
    before = {
        path.relative_to(source).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in source.rglob("*")
        if path.is_file()
    }
    report = export_session.export_session(source, tmp_path / "export")
    assert report.included == []
    manifest = json.loads((report.out / "manifest.json").read_text())
    portable = manifest["replay_inputs"]
    assert portable["status"] == "preserved"
    assert len(portable["native_attempts"]) == 2
    assert all("shot_number" not in attempt for attempt in portable["native_attempts"])
    extracted = tmp_path / "relocated"
    archive = shutil.make_archive(str(tmp_path / "portable"), "zip", report.out / portable["dir"])
    shutil.unpack_archive(archive, extracted)
    shutil.rmtree(root)
    relocated_session = extracted / session.name
    from scripts.analysis import analyze_tester_session as runner

    fresh = replay_raw_fusion.replay(runner._replay_args(relocated_session, 1, extracted))[
        "stages"
    ]["full_shot"]
    if loss == "rolling_buffer_capture":
        assert all(record["value"] is None for record in fresh["metrics"].values())
    else:
        assert fresh["metrics"]["ball_speed"]["value"] == pytest.approx(100.7, abs=0.3)
    if loss == "camera_capture":
        assert fresh["errors"]["camera"] == "camera raw capture unavailable"
    assert fresh["source_published"] is False
    for entry in portable["files"]:
        assert (
            hashlib.sha256((extracted / entry["path"]).read_bytes()).hexdigest()
            == before[entry["path"]]
            == entry["sha256"]
        )
    assert (
        extracted / noevent.relative_to(source) / "iwr-dump.partial.bin"
    ).read_bytes() == b"partial original bytes"


def test_ambiguous_basename_is_not_used_for_native_pairing(tmp_path):
    _, source, session, folder, events = native_signals(tmp_path)
    other = folder.parent / "attempt-002"
    shutil.copytree(folder, other)
    next(event for event in events if event["type"] == "iwr6843_capture")["capture_path"] = (
        "/missing/iwr-dump.bin"
    )
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    report = export_session.export_session(source, tmp_path / "export")
    assert report.included == []
    assert "radar_dump_missing_on_disk" in report.excluded[1]


@pytest.mark.parametrize(
    "fault",
    [
        "missing_sidecar",
        "digest",
        "generation",
        "event_id",
        "missing_binding",
        "boolean_generation",
        "transplanted_attempt",
        "no_source",
        "boolean_source",
        "boolean_event",
        "foreign_event_session",
    ],
)
def test_native_raw_identity_fault_refused_by_replay_and_paired_export(tmp_path, fault):
    _, source, _, folder, events = native_signals(tmp_path)
    if fault == "missing_sidecar":
        (folder / "RESULT.json").unlink()
    elif fault == "digest":
        (folder / "iwr-dump.bin").write_bytes(b"changed")
    elif fault == "generation":
        held = json.loads((folder / "iwr-held.json").read_text())
        held["record"]["generation"] += 1
        (folder / "iwr-held.json").write_text(json.dumps(held))
    elif fault == "missing_binding":
        next(event for event in events if event["type"] == "shot_detected").pop(
            "native_sensor_timing"
        )
    elif fault == "no_source":
        events[:] = [event for event in events if event["type"] != "shot_detected"]
    elif fault == "boolean_event":
        next(event for event in events if event["type"] == "iwr6843_capture")["shot_number"] = True
    elif fault == "foreign_event_session":
        next(event for event in events if event["type"] == "iwr6843_capture")["session_uuid"] = (
            "foreign"
        )
    elif fault == "boolean_source":
        next(event for event in events if event["type"] == "shot_detected")["native_sensor_timing"][
            "iwr_generation"
        ] = True
    elif fault == "boolean_generation":
        for name in ("RESULT.json", "fusion-association.json"):
            path = folder / name
            payload = json.loads(path.read_text())
            payload["iwr_generation"] = True
            if name == "RESULT.json":
                payload["iwr_trigger_observation"]["expected_generation"] = True
            path.write_text(json.dumps(payload))
        path = folder / "iwr-held.json"
        path.write_text(json.dumps({"record": {"shot_id": 11, "generation": True}}))
        next(event for event in events if event["type"] == "shot_detected")["native_sensor_timing"][
            "iwr_generation"
        ] = True
    else:
        association = json.loads((folder / "fusion-association.json").read_text())
        association["event_id"] = "other-event"
        (folder / "fusion-association.json").write_text(json.dumps(association))
        if fault == "transplanted_attempt":
            result = json.loads((folder / "RESULT.json").read_text())
            result["iwr_shot_id"] = result["iwr_trigger_observation"]["expected_shot_id"] = 12
            (folder / "RESULT.json").write_text(json.dumps(result))
            held = json.loads((folder / "iwr-held.json").read_text())
            held["record"]["shot_id"] = 12
            (folder / "iwr-held.json").write_text(json.dumps(held))
            association["iwr_shot_id"] = 12
            (folder / "fusion-association.json").write_text(json.dumps(association))
    session = next(source.glob("session_*.jsonl"))
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    assert replay_raw_fusion._saved_iwr_raw(events, source)[-1] is not None
    report = export_session.export_session(source, tmp_path / "export")
    assert report.included == []
    assert any("native" in reason.lower() for reason in report.excluded[1])


@pytest.mark.parametrize("recorded_hash", [True, False])
def test_export_refuses_stale_replay_destination_and_preserves_reference_photo(
    tmp_path, recorded_hash
):
    _, source, session, _, events = native_signals(tmp_path)
    photo = source / "face-photos" / "shot-0001.pgm"
    photo.parent.mkdir()
    photo.write_bytes(b"original face photo")
    events.append(
        {
            "type": "face_photo",
            "path": "face-photos/shot-0001.pgm",
            "sha256": hashlib.sha256(photo.read_bytes()).hexdigest(),
            "shot_number": 1,
        }
    )
    if not recorded_hash:
        events[-1].pop("sha256")
    session.write_text("".join(json.dumps(event) + "\n" for event in events))
    out = tmp_path / "export"
    report = export_session.export_session(source, out)
    assert not report.problems
    reference = json.loads((out / "manifest.json").read_text())["replay_inputs"][
        "reference_photos"
    ][0]
    assert reference["status"] == ("preserved" if recorded_hash else "unverified_legacy")
    assert (out / "replay_inputs/face-photos/shot-0001.pgm").read_bytes() == photo.read_bytes()
    before = (out / "manifest.json").read_bytes()
    assert export_session.export_session(source, out).problems
    assert (out / "manifest.json").read_bytes() == before
    assert export_session.validate_export(out) == []
    (out / "replay_inputs/face-photos/shot-0001.pgm").write_bytes(b"altered")
    assert any("replay input differs" in problem for problem in export_session.validate_export(out))
