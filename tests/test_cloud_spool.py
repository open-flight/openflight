"""Tests for the openflight-cloud spool-and-retry sidecar mechanics."""

import json
import threading
import time
from datetime import datetime, timedelta

from openflight.cloud import spool


def _session(tmp_path, name="session_20260614_120000_range.jsonl"):
    path = tmp_path / name
    path.write_text('{"type":"session_start"}\n')
    return path


class TestDiscovery:
    def test_session_files_finds_only_session_jsonl(self, tmp_path):
        _session(tmp_path, "session_a.jsonl")
        _session(tmp_path, "session_b.jsonl")
        (tmp_path / "radar_raw_x.log").write_text("noise")
        (tmp_path / "other.jsonl").write_text("{}")
        found = {p.name for p in spool.session_files(tmp_path)}
        assert found == {"session_a.jsonl", "session_b.jsonl"}

    def test_session_files_empty_when_dir_missing(self, tmp_path):
        assert spool.session_files(tmp_path / "nope") == []

    def test_pending_excludes_pushed_and_parked(self, tmp_path):
        a = _session(tmp_path, "session_a.jsonl")
        b = _session(tmp_path, "session_b.jsonl")
        c = _session(tmp_path, "session_c.jsonl")
        spool.mark_pushed(b, session_id="id-b", shot_count=3)
        spool.mark_parked(c, reason="quota_exceeded", attempts=20, last_error="402")
        pending = {p.name for p in spool.pending_sessions(tmp_path)}
        assert pending == {"session_a.jsonl"}
        assert a  # referenced


class TestPushedMarker:
    def test_mark_pushed_creates_sidecar(self, tmp_path):
        path = _session(tmp_path)
        spool.mark_pushed(path, session_id="abc", shot_count=5)
        marker = tmp_path / (path.name + ".pushed")
        assert marker.exists()
        data = json.loads(marker.read_text())
        assert data["session_id"] == "abc"
        assert data["shot_count"] == 5
        assert spool.is_pushed(path)

    def test_mark_pushed_clears_attempt_state(self, tmp_path):
        path = _session(tmp_path)
        spool.record_failure(path, "5xx")
        spool.mark_pushed(path, session_id="abc", shot_count=1)
        assert spool.read_attempts(path) == 0
        assert not (tmp_path / (path.name + ".state")).exists()


class TestParkedMarker:
    def test_mark_parked_creates_sidecar(self, tmp_path):
        path = _session(tmp_path)
        spool.mark_parked(path, reason="invalid_session_id", attempts=1, last_error="422")
        marker = tmp_path / (path.name + ".parked")
        assert marker.exists()
        data = json.loads(marker.read_text())
        assert data["reason"] == "invalid_session_id"
        assert data["attempts"] == 1
        assert data["last_error"] == "422"
        assert spool.is_parked(path)


class TestAttemptCounter:
    def test_attempts_start_at_zero(self, tmp_path):
        path = _session(tmp_path)
        assert spool.read_attempts(path) == 0

    def test_record_failure_increments_and_returns_count(self, tmp_path):
        path = _session(tmp_path)
        assert spool.record_failure(path, "5xx") == 1
        assert spool.record_failure(path, "5xx") == 2
        assert spool.read_attempts(path) == 2

    def test_record_failure_stores_last_error(self, tmp_path):
        path = _session(tmp_path)
        spool.record_failure(path, "boom")
        state = json.loads((tmp_path / (path.name + ".state")).read_text())
        assert state["last_error"] == "boom"

    def test_record_failure_parks_after_max_attempts(self, tmp_path):
        path = _session(tmp_path)
        for _ in range(spool.MAX_ATTEMPTS - 1):
            spool.record_failure(path, "5xx")
        assert not spool.is_parked(path)
        spool.record_failure(path, "5xx")
        assert spool.is_parked(path)
        assert spool.read_attempts(path) == spool.MAX_ATTEMPTS


class TestCooldown:
    def test_no_cooldown_by_default(self, tmp_path):
        path = _session(tmp_path)
        assert spool.in_cooldown(path, now=1000.0) is False

    def test_record_cooldown_blocks_until_elapsed(self, tmp_path):
        path = _session(tmp_path)
        spool.record_cooldown(path, "quota_exceeded", seconds=100, now=1000.0)
        assert spool.in_cooldown(path, now=1050.0) is True
        assert spool.in_cooldown(path, now=1101.0) is False

    def test_cooldown_does_not_park(self, tmp_path):
        path = _session(tmp_path)
        spool.record_cooldown(path, "quota_exceeded", seconds=100, now=1000.0)
        assert not spool.is_parked(path)


class TestClearMarkers:
    def test_clears_parked_and_state_keeps_pushed_by_default(self, tmp_path):
        path = _session(tmp_path)
        spool.mark_pushed(path, "id", 1)
        spool.mark_parked(path, reason="r", attempts=2, last_error="e")
        spool.record_failure(path, "e")  # writes .state
        cleared = spool.clear_markers(path)
        assert spool.PARKED_SUFFIX in cleared
        assert spool.STATE_SUFFIX in cleared
        assert spool.PUSHED_SUFFIX not in cleared
        assert spool.is_pushed(path)
        assert not spool.is_parked(path)

    def test_include_pushed_clears_everything(self, tmp_path):
        path = _session(tmp_path)
        spool.mark_pushed(path, "id", 1)
        cleared = spool.clear_markers(path, include_pushed=True)
        assert spool.PUSHED_SUFFIX in cleared
        assert not spool.is_pushed(path)

    def test_returns_empty_when_no_markers(self, tmp_path):
        path = _session(tmp_path)
        assert spool.clear_markers(path) == []

    def test_after_clear_session_is_pending_again(self, tmp_path):
        a = _session(tmp_path, "session_a.jsonl")
        spool.mark_parked(a, reason="r", attempts=20, last_error="e")
        assert a not in spool.pending_sessions(tmp_path)
        spool.clear_markers(a)
        assert a in spool.pending_sessions(tmp_path)


class TestStatusSummary:
    def test_summarizes_counts(self, tmp_path):
        a = _session(tmp_path, "session_a.jsonl")
        b = _session(tmp_path, "session_b.jsonl")
        c = _session(tmp_path, "session_c.jsonl")
        spool.mark_pushed(a, session_id="a", shot_count=1)
        spool.mark_parked(b, reason="r", attempts=20, last_error="402")
        assert c
        summary = spool.summarize(tmp_path)
        assert summary["pushed"] == 1
        assert summary["parked"] == 1
        assert summary["pending"] == 1
        assert summary["total"] == 3


class TestRetention:
    """Old, fully uploaded local copies are pruned to bound disk growth."""

    def test_prune_removes_old_pushed_session_and_sidecars(self, tmp_path):
        path = _session(tmp_path)
        spool.mark_pushed(path, "sid-1", 2)
        future = time.time() + 31 * 86400  # marker now reads as 31 days old

        deleted = spool.prune_pushed(tmp_path, now=future)

        assert deleted == [path.name]
        assert not path.exists()
        assert not (tmp_path / (path.name + spool.PUSHED_SUFFIX)).exists()

    def test_prune_keeps_recently_pushed_session(self, tmp_path):
        path = _session(tmp_path)
        spool.mark_pushed(path, "sid-1", 2)

        assert spool.prune_pushed(tmp_path) == []
        assert path.exists()

    def test_prune_keeps_pushed_session_with_captures_queued(self, tmp_path):
        path = _session(tmp_path)
        spool.mark_pushed(
            path,
            "sid-1",
            2,
            captures=[{"path": "/tmp/l3.bin", "shot_number": 0, "kind": "l3"}],
        )
        future = time.time() + 31 * 86400

        assert spool.prune_pushed(tmp_path, now=future) == []
        assert path.exists()
        assert spool.pending_captures(path)

    def test_prune_keeps_pushed_session_with_parked_captures(self, tmp_path):
        """A capture that reached MAX_ATTEMPTS leaves the pending queue and
        parks; pruning the session then would strand the parked metadata, and
        a later targeted retry could no longer reconstruct the queue."""
        path = _session(tmp_path)
        spool.mark_pushed(
            path,
            "sid-1",
            2,
            captures=[{"path": "/tmp/l3.bin", "shot_number": 0, "kind": "l3"}],
        )
        spool.save_capture_queue(
            path,
            [],
            [{"path": "/tmp/l3.bin", "shot_number": 0, "kind": "l3", "reason": "max_attempts"}],
        )
        future = time.time() + 31 * 86400

        assert spool.prune_pushed(tmp_path, now=future) == []
        assert path.exists()
        assert spool.read_pushed(path)["captures_parked"]

    def test_prune_never_touches_pending_or_parked_sessions(self, tmp_path):
        pending = _session(tmp_path, "session_pending.jsonl")
        parked = _session(tmp_path, "session_parked.jsonl")
        spool.mark_parked(parked, reason="client_error", attempts=1, last_error="422")
        future = time.time() + 400 * 86400

        assert spool.prune_pushed(tmp_path, now=future) == []
        assert pending.exists()
        assert parked.exists()

    def test_prune_keeps_session_with_unreadable_pushed_at(self, tmp_path):
        path = _session(tmp_path)
        spool.mark_pushed(path, "sid-1", 2)
        marker = tmp_path / (path.name + spool.PUSHED_SUFFIX)
        marker.write_text(json.dumps({"session_id": "sid-1"}))  # no pushed_at
        future = time.time() + 400 * 86400

        assert spool.prune_pushed(tmp_path, now=future) == []
        assert path.exists()

    def test_prune_removes_sidecars_but_keeps_newer_pushed_sessions(self, tmp_path):
        old_session = _session(tmp_path, "session_old.jsonl")
        new_session = _session(tmp_path, "session_new.jsonl")
        spool.mark_pushed(old_session, "old", 1)
        spool.mark_pushed(new_session, "new", 1)
        marker = old_session.with_name(old_session.name + spool.PUSHED_SUFFIX)
        data = json.loads(marker.read_text())
        data["pushed_at"] = (datetime.now() - timedelta(days=31)).isoformat()
        marker.write_text(json.dumps(data))

        deleted = spool.prune_pushed(tmp_path)

        assert deleted == ["session_old.jsonl"]
        assert new_session.exists()
        assert spool.is_pushed(new_session)

    def test_prune_keeps_pushed_session_that_grew_after_upload(self, tmp_path):
        """A mid-session push uploads the current shots and marks the file; the
        logger then appends more shots. Pruning must retain the file — the
        accepted upload never covered the appended results."""
        path = _session(tmp_path)
        spool.mark_pushed(path, "sid-1", 2)  # records the version at upload
        future = time.time() + 31 * 86400
        # Simulate the logger appending a shot after the upload.
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "shot_detected", "ball_speed_mph": 95}) + "\n")

        assert spool.prune_pushed(tmp_path, now=future) == []
        assert path.exists()

    def test_prune_keeps_session_whose_marker_has_no_version(self, tmp_path):
        """A marker that predates version recording cannot establish that the
        accepted upload covered the file as it stands; pruning retains it."""
        path = _session(tmp_path)
        marker = tmp_path / (path.name + spool.PUSHED_SUFFIX)
        old = (datetime.now() - timedelta(days=31)).isoformat()
        marker.write_text(json.dumps({"session_id": "sid-1", "shot_count": 2, "pushed_at": old}))

        assert spool.prune_pushed(tmp_path) == []
        assert path.exists()

    def test_mark_pushed_records_file_version(self, tmp_path):
        """mark_pushed records the file version (stat'ed when omitted, or the
        caller's) so prune can verify the upload covered the file."""
        path = _session(tmp_path)
        stat = path.stat()
        spool.mark_pushed(path, "sid-1", 2)
        marker = spool.read_pushed(path)
        assert marker["file_size"] == stat.st_size
        assert marker["file_mtime"] == stat.st_mtime

        # An explicit version from the upload path wins when provided.
        spool.mark_pushed(path, "sid-2", 3, file_size=123, file_mtime=456.0)
        marker = spool.read_pushed(path)
        assert marker["file_size"] == 123
        assert marker["file_mtime"] == 456.0


class TestSpoolLock:
    """The spool lock is the shared exclusion every mutation path relies on."""

    def test_second_holder_waits_for_the_first(self, tmp_path):
        entered = []
        with spool.spool_lock(tmp_path):

            def worker():
                with spool.spool_lock(tmp_path):
                    entered.append(time.monotonic())

            thread = threading.Thread(target=worker)
            thread.start()
            time.sleep(0.15)
            # While this holder is inside, the worker must still be blocked.
            assert entered == []
        # Leaving the with-block releases the lock; the worker now proceeds.
        thread.join(timeout=5)
        assert len(entered) == 1

    def test_holders_release_for_later_callers(self, tmp_path):
        with spool.spool_lock(tmp_path):
            pass
        with spool.spool_lock(tmp_path):
            pass  # would hang forever if the first holder leaked the lock

    def test_lock_file_is_not_a_session(self, tmp_path):
        with spool.spool_lock(tmp_path):
            pass
        assert spool.session_files(tmp_path) == []
        assert (tmp_path / spool.SPOOL_LOCK_NAME).exists()

    def test_missing_log_dir_is_created(self, tmp_path):
        target = tmp_path / "spool"
        with spool.spool_lock(target):
            assert target.is_dir()
