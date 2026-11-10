"""Real photo producers remain readable and portable without inventing shot identity."""

import hashlib
import json
import shutil
import zipfile
from datetime import datetime

import pytest

from openflight import server, tester_hooks
from openflight.launch_monitor import Shot
from openflight.raw_radar_replay import load_session_events
from openflight.session_logger import SessionLogger
from openflight.session_review import build_session_review
from tests.test_free_play_reach import TESTER, kiosk as _kiosk_fixture

kiosk = _kiosk_fixture


def test_normal_native_stale_skip_cannot_resume_current_photo_pause(kiosk, monkeypatch):
    monkeypatch.setitem(tester_hooks.free_play_config, "session_mode", "normal_native")
    paused = kiosk.client.post("/api/free-play/pause", json={"cause": "photo"})
    assert paused.status_code == 200
    current = paused.get_json()["paused"]["photo_target"]
    stale = {**current, "run_id": "older-run"}
    response = kiosk.client.post(
        "/api/free-play/photo", json={"action": "skip", "photo_target": stale}
    )
    assert response.status_code == 409
    assert tester_hooks.free_play_pause["photo_target"] == current
    response = kiosk.client.post(
        "/api/free-play/photo", json={"action": "skip", "photo_target": current}
    )
    assert response.status_code == 200
    assert not tester_hooks.free_play_pause


def test_normal_native_skip_can_abandon_its_own_obsolete_photo_target(kiosk, monkeypatch):
    monkeypatch.setitem(tester_hooks.free_play_config, "session_mode", "normal_native")
    paused = kiosk.client.post("/api/free-play/pause", json={"cause": "photo"})
    assert paused.status_code == 200
    current = paused.get_json()["paused"]["photo_target"]
    monkeypatch.setattr(tester_hooks, "_photo_target", lambda: {**current, "shot_number": 999})
    response = kiosk.client.post(
        "/api/free-play/photo", json={"action": "skip", "photo_target": current}
    )
    assert response.status_code == 200
    assert not tester_hooks.free_play_pause


def _logger(root, run, kiosk, monkeypatch):
    folder = root / TESTER / "arm6" / "paired" / run
    log = SessionLogger(log_dir=folder, enabled=True)
    logical_run = f"logical-{run}"
    log.start_session(config={"free_play": {"tester_id": TESTER, "run_id": logical_run}})
    monkeypatch.setattr(server, "get_session_logger", lambda: log)
    monkeypatch.setitem(tester_hooks.free_play_config, "run_id", logical_run)
    return log


def _photo(kiosk, action="capture"):
    paused = kiosk.client.post("/api/free-play/pause", json={"cause": "photo"})
    assert paused.status_code == 200, paused.get_json()
    response = kiosk.client.post(
        "/api/free-play/photo",
        json={
            "action": action,
            "photo_target": paused.get_json()["paused"]["photo_target"],
        },
    )
    assert response.status_code == 200, response.get_json()
    return response.get_json()["photo"]


def _numbered_events(log):
    log.log_shot(Shot(timestamp=datetime.now(), ball_speed_mph=70.0, shot_number=1))
    log.log_event(
        "capture_candidate",
        {
            "shot_number": 2,
            "candidate": {"shot_number": 2, "ball_speed_mph": 65.0},
            "strike_corroboration": {"status": "unconfirmed"},
        },
    )


def test_real_writer_before_first_capture_and_skip_then_shots_are_readable(
    tmp_path, kiosk, monkeypatch
):
    log = _logger(tmp_path / "sessions", "run-01", kiosk, monkeypatch)
    monkeypatch.setattr(server, "_shot_sequence_number", 0)
    photo = _photo(kiosk)
    assert photo["shot_number"] is None
    _photo(kiosk, "skip")
    _numbered_events(log)
    log.end_session()
    _digest, _start, events = load_session_events(log.session_path)
    for kind in ("face_photo", "face_photo_skipped"):
        event = next(row for row in events if row["type"] == kind)
        assert "shot_number" not in event
        assert event["photo_target"]["shot_number"] is None
    assert {e["shot_number"] for e in events if "shot_number" in e} == {1, 2}
    event = next(e for e in events if e["type"] == "face_photo")
    assert event["sha256"] == hashlib.sha256((log.log_dir / photo["path"]).read_bytes()).hexdigest()


def test_relocated_review_keeps_duplicate_bound_and_unlinked_photos_by_run(
    tmp_path, kiosk, monkeypatch
):
    source = tmp_path / "source"
    for run in ("run-01", "run-02"):
        log = _logger(source, run, kiosk, monkeypatch)
        monkeypatch.setattr(server, "_shot_sequence_number", 0)
        _photo(kiosk)
        monkeypatch.setattr(server, "_shot_sequence_number", 1)
        _photo(kiosk)
        _photo(kiosk)
        monkeypatch.setattr(server, "_shot_sequence_number", 2)
        _photo(kiosk)
        _numbered_events(log)
        log.end_session()
    extracted = tmp_path / "extracted"
    shutil.copytree(source, extracted)
    shutil.rmtree(source)
    review = build_session_review(extracted, TESTER, analysis={})
    assert len(review["unlinked_reference_photos"]) == 2
    for attempt in review["attempts"]:
        photos = attempt["evidence"]["reference_photos"]
        assert len(photos) == (2 if attempt["shot_number"] == 1 else 1)
        for photo in photos:
            assert photo["integrity"] == "verified"
            assert f"/{attempt['run']}/" in photo["path"]
            assert photo["session_uuid"] == attempt["session_uuid"]
            assert (extracted / photo["path"]).is_file()


def test_real_photo_writer_export_zip_extract_review_keeps_run_and_raw_identity(
    tmp_path, kiosk, monkeypatch
):
    from scripts.analysis import export_session

    source = tmp_path / "original"
    relocated = tmp_path / "relocated"
    for run in ("run-01", "run-02"):
        log = _logger(source, run, kiosk, monkeypatch)
        monkeypatch.setattr(server, "_shot_sequence_number", 0)
        _photo(kiosk)
        _photo(kiosk, "skip")
        monkeypatch.setattr(server, "_shot_sequence_number", 1)
        _photo(kiosk)
        _photo(kiosk)
        monkeypatch.setattr(server, "_shot_sequence_number", 2)
        _photo(kiosk)
        _numbered_events(log)
        log.end_session()
        report = export_session.export_session(log.log_dir, tmp_path / f"export-{run}")
        manifest = json.loads((report.out / "manifest.json").read_text())
        portable = report.out / manifest["replay_inputs"]["dir"]
        archive_path = shutil.make_archive(str(tmp_path / run), "zip", portable)
        destination = relocated / TESTER / "arm6" / "paired" / run
        with zipfile.ZipFile(archive_path) as archive:
            assert archive.testzip() is None
            archive.extractall(destination)
        for item in manifest["replay_inputs"]["files"]:
            assert (
                hashlib.sha256((destination / item["path"]).read_bytes()).hexdigest()
                == item["sha256"]
            )
        shutil.rmtree(report.out)
    shutil.rmtree(source)
    review = build_session_review(relocated, TESTER, analysis={})
    assert len(review["attempts"]) == 4
    assert len(review["unlinked_reference_photos"]) == 2
    for attempt in review["attempts"]:
        references = attempt["evidence"]["reference_photos"]
        assert len(references) == (2 if attempt["shot_number"] == 1 else 1)
        for reference in references:
            assert reference["integrity"] == "verified"
            assert reference["run_id"] == f"logical-{attempt['run']}"
            assert reference["session_uuid"] == attempt["session_uuid"]
            assert reference["shot_number"] == attempt["shot_number"]
            assert (relocated / reference["path"]).is_file()


@pytest.mark.parametrize(
    "fault",
    ["session", "run", "target_shot", "target_bool", "anonymous", "path", "hash", "missing"],
)
def test_invalid_reference_is_reported_without_attaching_to_a_shot(
    tmp_path, kiosk, monkeypatch, fault
):
    root = tmp_path / "sessions"
    log = _logger(root, "run-01", kiosk, monkeypatch)
    monkeypatch.setattr(server, "_shot_sequence_number", 1)
    photo = _photo(kiosk)
    _numbered_events(log)
    log.end_session()
    rows = [json.loads(line) for line in log.session_path.read_text().splitlines()]
    event = next(row for row in rows if row["type"] == "face_photo")
    if fault == "session":
        event["photo_target"] = {**event, "session_uuid": "other"}
    elif fault == "run":
        event["run_id"] = "other"
    elif fault == "target_shot":
        event["photo_target"] = {**event, "shot_number": 2}
    elif fault == "target_bool":
        event["photo_target"]["shot_number"] = True
    elif fault == "anonymous":
        for key in ("photo_target", "session_uuid", "run_id", "tester_id"):
            event.pop(key, None)
    elif fault == "path":
        event["path"] = "../run-02/face-photos/shot-0001.pgm"
    elif fault == "hash":
        event["sha256"] = "0" * 64
    else:
        (log.log_dir / photo["path"]).unlink()
    log.session_path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    review = build_session_review(root, TESTER, analysis={})
    assert all(not row["evidence"]["reference_photos"] for row in review["attempts"])
    assert len(review["unlinked_reference_photos"]) == 1
    assert review["unlinked_reference_photos"][0]["reason"]


def test_skip_after_session_change_keeps_old_target_without_poisoning_new_log(
    tmp_path, kiosk, monkeypatch
):
    root = tmp_path / "sessions"
    old = _logger(root, "run-01", kiosk, monkeypatch)
    monkeypatch.setattr(server, "_shot_sequence_number", 1)
    pause = kiosk.client.post("/api/free-play/pause", json={"cause": "photo"}).get_json()
    target = pause["paused"]["photo_target"]
    old.end_session()
    current = _logger(root, "run-02", kiosk, monkeypatch)
    response = kiosk.client.post("/api/free-play/photo", json={"action": "skip"})
    assert response.status_code == 200
    assert response.get_json()["paused"] is None
    current.end_session()
    _, _, events = load_session_events(current.session_path)
    skipped = next(e for e in events if e["type"] == "face_photo_skipped")
    assert skipped["photo_target"] == target
    assert "shot_number" not in skipped
    assert "changed" in skipped["reason"]


def test_unhashed_reference_with_recorded_identity_stays_explicitly_unverified(
    tmp_path, kiosk, monkeypatch
):
    root = tmp_path / "sessions"
    log = _logger(root, "run-01", kiosk, monkeypatch)
    monkeypatch.setattr(server, "_shot_sequence_number", 1)
    _photo(kiosk)
    _numbered_events(log)
    log.end_session()
    rows = [json.loads(line) for line in log.session_path.read_text().splitlines()]
    photo = next(row for row in rows if row["type"] == "face_photo")
    photo.pop("sha256")
    photo.pop("photo_target")
    log.session_path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    review = build_session_review(root, TESTER, analysis={})
    reference = review["attempts"][0]["evidence"]["reference_photos"][0]
    assert reference["integrity"] == "unverified_legacy"
    assert reference["path"].endswith("shot-0001.pgm")


@pytest.mark.parametrize("field,value", [("shot_number", True), ("session_uuid", "other-session")])
def test_strict_reader_still_refuses_invalid_bound_photo_identity(
    tmp_path, kiosk, monkeypatch, field, value
):
    log = _logger(tmp_path / "sessions", "run-01", kiosk, monkeypatch)
    monkeypatch.setattr(server, "_shot_sequence_number", 1)
    _photo(kiosk)
    _numbered_events(log)
    log.end_session()
    rows = [json.loads(line) for line in log.session_path.read_text().splitlines()]
    next(row for row in rows if row["type"] == "face_photo")[field] = value
    log.session_path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    with pytest.raises(ValueError):
        load_session_events(log.session_path)
