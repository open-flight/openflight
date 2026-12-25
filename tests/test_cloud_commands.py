"""Tests for openflight-cloud command orchestration (link/push/status)."""

import contextlib
import json
from datetime import datetime, timedelta

from openflight.cloud import commands, spool
from openflight.cloud.client import LinkPoll, LinkStart, UploadResult
from openflight.cloud.config import CloudConfig


class FakeClient:
    def __init__(self, *, healthy=True, link_start=None, polls=None, uploads=None):
        self._healthy = healthy
        self._link_start = link_start
        self._polls = list(polls or [])
        self._uploads = list(uploads or [])
        self.uploaded = []

    def health(self):
        return self._healthy

    def device_link_start(self, device_name, client_version):
        return self._link_start

    def device_link_poll(self, poll_token):
        return self._polls.pop(0)

    def upload_session(self, session_id, body):
        self.uploaded.append(session_id)
        return self._uploads.pop(0)


def _write_session(tmp_path, name, *entries):
    path = tmp_path / name
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
    return path


def _linked_config():
    return CloudConfig(
        endpoint="https://e.test",
        device_token="of_device_tok",
        device_id="dev-1",
        enabled=True,
    )


class TestPush:
    def test_offline_short_circuits(self, tmp_path):
        _write_session(tmp_path, "session_a.jsonl", {"type": "session_start"})
        client = FakeClient(healthy=False)
        out = []
        result = commands.cmd_push(_linked_config(), tmp_path, client, out=out.append)
        assert result["offline"] is True
        assert client.uploaded == []

    def test_inactive_config_is_noop(self, tmp_path):
        _write_session(tmp_path, "session_a.jsonl", {"type": "session_start"})
        config = CloudConfig(enabled=False)
        client = FakeClient()
        result = commands.cmd_push(config, tmp_path, client, out=lambda _m: None)
        assert result["skipped"] == "inactive"
        assert client.uploaded == []

    def test_success_marks_pushed(self, tmp_path):
        path = _write_session(
            tmp_path,
            "session_a.jsonl",
            {"type": "session_start", "session_uuid": "1f0e9c2a-7b3d-4e5f-8a9b-0c1d2e3f4a5b"},
            {"type": "shot_detected", "ball_speed_mph": 90},
        )
        client = FakeClient(
            uploads=[UploadResult(201, action="success", session_id="x", shot_count=1)]
        )
        result = commands.cmd_push(_linked_config(), tmp_path, client, out=lambda _m: None)
        assert client.uploaded == ["1f0e9c2a-7b3d-4e5f-8a9b-0c1d2e3f4a5b"]
        assert spool.is_pushed(path)
        assert result["uploaded"] == 1

    def test_dry_run_does_not_upload_or_mark(self, tmp_path):
        path = _write_session(
            tmp_path,
            "session_a.jsonl",
            {"type": "session_start", "session_uuid": "u"},
            {"type": "shot_detected", "ball_speed_mph": 90},
            {"type": "rolling_buffer_capture", "i_samples": [1, 2, 3]},
        )
        client = FakeClient()
        out = []
        commands.cmd_push(_linked_config(), tmp_path, client, dry_run=True, out=out.append)
        assert client.uploaded == []
        assert not spool.is_pushed(path)
        printed = "\n".join(out)
        # The privacy answer: shows kept types, hides dropped raw data.
        assert "shot_detected" in printed
        assert "session_start" in printed
        assert "rolling_buffer_capture" not in printed

    def test_relink_stops_and_flags(self, tmp_path):
        _write_session(tmp_path, "session_a.jsonl", {"type": "session_start", "session_uuid": "a"})
        _write_session(tmp_path, "session_b.jsonl", {"type": "session_start", "session_uuid": "b"})
        client = FakeClient(
            uploads=[UploadResult(401, action="relink", reason="invalid_or_revoked_token")]
        )
        result = commands.cmd_push(_linked_config(), tmp_path, client, out=lambda _m: None)
        assert result["needs_relink"] is True
        # Stops after the first 401 — does not attempt the second session.
        assert len(client.uploaded) == 1

    def test_park_on_422(self, tmp_path):
        path = _write_session(
            tmp_path, "session_a.jsonl", {"type": "session_start", "session_uuid": "a"}
        )
        client = FakeClient(uploads=[UploadResult(422, action="park", reason="invalid_gzip")])
        commands.cmd_push(_linked_config(), tmp_path, client, out=lambda _m: None)
        assert spool.is_parked(path)

    def test_quota_sets_cooldown_not_park(self, tmp_path):
        path = _write_session(
            tmp_path, "session_a.jsonl", {"type": "session_start", "session_uuid": "a"}
        )
        client = FakeClient(uploads=[UploadResult(402, action="quota", reason="quota_exceeded")])
        commands.cmd_push(_linked_config(), tmp_path, client, out=lambda _m: None)
        assert not spool.is_parked(path)
        assert spool.in_cooldown(path)

    def test_5xx_records_failure_and_leaves_pending(self, tmp_path):
        path = _write_session(
            tmp_path, "session_a.jsonl", {"type": "session_start", "session_uuid": "a"}
        )
        client = FakeClient(uploads=[UploadResult(503, action="retry")])
        commands.cmd_push(_linked_config(), tmp_path, client, out=lambda _m: None)
        assert spool.read_attempts(path) == 1
        assert not spool.is_pushed(path)
        assert not spool.is_parked(path)

    def test_oversize_body_parks(self, tmp_path, monkeypatch):
        path = _write_session(
            tmp_path, "session_a.jsonl", {"type": "shot_detected", "ball_speed_mph": 90}
        )
        from openflight.cloud import filtering

        monkeypatch.setattr(filtering, "MAX_GZIP_BYTES", 1)
        client = FakeClient(uploads=[UploadResult(201, action="success")])
        commands.cmd_push(_linked_config(), tmp_path, client, out=lambda _m: None)
        assert client.uploaded == []
        assert spool.is_parked(path)

    def test_skips_sessions_in_cooldown(self, tmp_path):
        path = _write_session(
            tmp_path, "session_a.jsonl", {"type": "session_start", "session_uuid": "a"}
        )
        spool.record_cooldown(path, "quota_exceeded", seconds=spool.QUOTA_COOLDOWN_S)
        client = FakeClient(uploads=[UploadResult(201, action="success")])
        result = commands.cmd_push(_linked_config(), tmp_path, client, out=lambda _m: None)
        assert client.uploaded == []
        assert result["deferred"] == 1

    def _age_pushed_marker(self, path):
        marker = path.with_name(path.name + spool.PUSHED_SUFFIX)
        data = json.loads(marker.read_text())
        data["pushed_at"] = (datetime.now() - timedelta(days=31)).isoformat()
        marker.write_text(json.dumps(data))
        return marker

    def test_push_prunes_old_pushed_sessions(self, tmp_path):
        old_session = _write_session(
            tmp_path,
            "session_old.jsonl",
            {"type": "session_start", "session_uuid": "old"},
        )
        spool.mark_pushed(old_session, "old", 1)
        marker = self._age_pushed_marker(old_session)

        result = commands.cmd_push(_linked_config(), tmp_path, FakeClient(), out=lambda _m: None)

        assert result["pruned"] == 1
        assert not old_session.exists()
        assert not marker.exists()

    def test_dry_run_does_not_prune(self, tmp_path):
        old_session = _write_session(
            tmp_path,
            "session_old.jsonl",
            {"type": "session_start", "session_uuid": "old"},
        )
        spool.mark_pushed(old_session, "old", 1)
        self._age_pushed_marker(old_session)

        commands.cmd_push(
            _linked_config(), tmp_path, FakeClient(), dry_run=True, out=lambda _m: None
        )

        assert old_session.exists()
        assert spool.is_pushed(old_session)

    def test_capture_pass_stop_prevents_prune(self, tmp_path):
        """A capture upload stopping on relink must not let the prune run:
        the stop condition is refreshed after the capture pass."""
        config = CloudConfig(
            endpoint="https://e.test",
            device_token="of_device_tok",
            device_id="dev-1",
            enabled=True,
            upload_raw=True,
        )
        capture_file = tmp_path / "cap.l3"
        capture_file.write_bytes(b"dump")
        # Pushed session with a capture queued behind it.
        live = _write_session(
            tmp_path,
            "session_a.jsonl",
            {"type": "session_start", "session_uuid": "a"},
        )
        spool.mark_pushed(live, "a", 1, captures=[{"path": str(capture_file), "shot_number": 1}])
        # Old pushed session: a prune candidate.
        old = _write_session(
            tmp_path,
            "session_old.jsonl",
            {"type": "session_start", "session_uuid": "old"},
        )
        spool.mark_pushed(old, "old", 1)
        self._age_pushed_marker(old)

        class CaptureStopsClient(FakeClient):
            def upload_capture(self, session_id, kind, shot_number, data, filename=None):
                return UploadResult(401, action="relink", reason="invalid_or_revoked_token")

        result = commands.cmd_push(config, tmp_path, CaptureStopsClient(), out=lambda _m: None)

        assert result["needs_relink"] is True
        assert result["pruned"] == 0
        assert old.exists()
        # The failed capture stays queued for the next pass.
        assert spool.pending_captures(live)

    def _spy_raw_mode(self, monkeypatch):
        """Record the raw_mode every filtering call sees."""
        from openflight.cloud import filtering

        seen = []
        real_filter = filtering.filter_session_file

        def spy(path, device_id, raw_mode=None, **kwargs):
            seen.append(raw_mode)
            return real_filter(path, device_id, raw_mode=raw_mode, **kwargs)

        monkeypatch.setattr(filtering, "filter_session_file", spy)
        return seen

    def test_push_rereads_raw_policy_under_the_lock(self, tmp_path, monkeypatch):
        """A push loads its config before it queues on the spool lock, while
        `raw off` saves without that lock: a push that waited must re-check
        the effective policy under the lock instead of filtering with the
        stale raw-on setting."""
        from openflight.cloud.config import save_config

        seen = self._spy_raw_mode(monkeypatch)
        config_path = tmp_path / "cloud.json"
        disk = _linked_config()
        disk.upload_raw = True
        save_config(disk, config_path)
        # The push process loaded its config (raw ON); the operator then ran
        # `raw off` while the push waited for the lock.
        queued = _linked_config()
        queued.upload_raw = True
        disk.upload_raw = False
        save_config(disk, config_path)

        path = _write_session(
            tmp_path,
            "session_a.jsonl",
            {"type": "session_start", "session_uuid": "a"},
            {"type": "shot_detected", "ball_speed_mph": 90},
        )
        client = FakeClient(uploads=[UploadResult(201, action="success", shot_count=1)])
        commands.cmd_push(queued, tmp_path, client, config_path=config_path, out=lambda _m: None)

        assert seen == [False]  # the on-disk raw-off won at admission
        assert client.uploaded == ["a"]
        assert spool.is_pushed(path)

    def test_push_without_config_file_keeps_the_loaded_policy(self, tmp_path, monkeypatch):
        """No config on disk (fresh install, tests): the caller's config
        stands — the refresh never invents a policy."""
        seen = self._spy_raw_mode(monkeypatch)
        queued = _linked_config()
        queued.upload_raw = True
        _write_session(
            tmp_path,
            "session_a.jsonl",
            {"type": "session_start", "session_uuid": "a"},
            {"type": "shot_detected", "ball_speed_mph": 90},
        )
        client = FakeClient(uploads=[UploadResult(201, action="success", shot_count=1)])
        commands.cmd_push(
            queued,
            tmp_path,
            client,
            config_path=tmp_path / "absent.json",
            out=lambda _m: None,
        )

        assert seen == [True]
        assert client.uploaded == ["a"]

    def test_push_aborts_when_destination_changed_under_the_lock(self, tmp_path):
        """A queued push must not apply a replacement config's raw opt-in to the
        old destination: when the endpoint/credential changed while it waited, it
        aborts and lets a fresh pass (with the new config) take over."""
        from openflight.cloud.config import save_config

        config_path = tmp_path / "cloud.json"
        disk = _linked_config()
        save_config(disk, config_path)
        queued = _linked_config()  # loaded before the wait (old destination)
        # The operator migrates to a new endpoint and enables raw while queued.
        disk.endpoint = "https://new.test"
        disk.device_token = "of_new_tok"
        disk.upload_raw = True
        save_config(disk, config_path)

        path = _write_session(
            tmp_path, "session_a.jsonl", {"type": "session_start", "session_uuid": "a"}
        )
        client = FakeClient(uploads=[UploadResult(201, action="success", shot_count=1)])
        result = commands.cmd_push(
            queued, tmp_path, client, config_path=config_path, out=lambda _m: None
        )

        assert client.uploaded == []  # nothing reached the old destination
        assert result["uploaded"] == 0
        assert result.get("skipped") == "config_changed"
        assert not spool.is_pushed(path)

    def test_push_aborts_when_disabled_under_the_lock_prevents_prune(self, tmp_path):
        """Disabling cloud sync while a push waits must stop it before any upload
        or local pruning: the guide promises enabled=false is a no-op, and the
        merge base had no prune effect."""
        from openflight.cloud.config import save_config

        config_path = tmp_path / "cloud.json"
        disk = _linked_config()
        save_config(disk, config_path)
        queued = _linked_config()  # active when loaded
        disk.enabled = False  # the operator disables it while queued
        save_config(disk, config_path)

        # Old pushed session: a prune candidate if the pass proceeded.
        old = _write_session(
            tmp_path, "session_old.jsonl", {"type": "session_start", "session_uuid": "old"}
        )
        spool.mark_pushed(old, "old", 1)
        self._age_pushed_marker(old)

        client = FakeClient()
        result = commands.cmd_push(
            queued, tmp_path, client, config_path=config_path, out=lambda _m: None
        )

        assert client.uploaded == []
        assert result.get("pruned", 0) == 0
        assert old.exists()  # not pruned — the disabled pass never reaches cleanup

    def test_dry_run_skips_candidate_pruned_concurrently(self, tmp_path, monkeypatch):
        """A dry run holds no spool lock: a concurrent real push may prune a
        retry candidate after the merge recorded it. The preview must skip it
        instead of crashing on FileNotFoundError."""
        from openflight.cloud import filtering

        old = _write_session(
            tmp_path, "session_old.jsonl", {"type": "session_start", "session_uuid": "old"}
        )
        spool.mark_pushed(old, "old", 1)
        self._age_pushed_marker(old)
        _write_session(
            tmp_path, "session_norm.jsonl", {"type": "session_start", "session_uuid": "norm"}
        )

        real_filter = filtering.filter_session_file

        def concurrent_prune(path, *args, **kwargs):
            # The concurrent real push pruned this candidate after the retry merge.
            if path.name == "session_old.jsonl":
                raise FileNotFoundError(str(path))
            return real_filter(path, *args, **kwargs)

        monkeypatch.setattr(filtering, "filter_session_file", concurrent_prune)

        messages = []
        # Must not raise: the vanished candidate is skipped, the survivor previewed.
        commands.cmd_push(
            _linked_config(),
            tmp_path,
            FakeClient(),
            dry_run=True,
            retry=True,
            session="old",
            out=messages.append,
        )

        joined = "\n".join(messages)
        assert "vanished before preview" in joined  # the pruned candidate is skipped
        assert "session norm" in joined  # the surviving candidate is still previewed

    def test_push_records_uploaded_file_version(self, tmp_path):
        """The production push path records the uploaded file version so a later
        prune can tell whether the file changed after upload."""
        path = _write_session(
            tmp_path,
            "session_a.jsonl",
            {"type": "session_start", "session_uuid": "a"},
            {"type": "shot_detected", "ball_speed_mph": 90},
        )
        client = FakeClient(uploads=[UploadResult(201, action="success", shot_count=1)])
        commands.cmd_push(_linked_config(), tmp_path, client, out=lambda _m: None)

        marker = spool.read_pushed(path)
        stat = path.stat()
        assert marker["file_size"] == stat.st_size
        assert marker["file_mtime"] == stat.st_mtime


class TestPushRetry:
    def test_retry_all_reuploads_parked_session(self, tmp_path):
        path = _write_session(
            tmp_path, "session_a.jsonl", {"type": "session_start", "session_uuid": "a"}
        )
        spool.mark_parked(path, reason="max_attempts", attempts=20, last_error="503")
        client = FakeClient(uploads=[UploadResult(201, action="success", shot_count=1)])
        result = commands.cmd_push(
            _linked_config(), tmp_path, client, retry=True, out=lambda _m: None
        )
        assert client.uploaded == ["a"]
        assert spool.is_pushed(path)
        assert result["uploaded"] == 1

    def test_retry_all_reuploads_cooled_down_session(self, tmp_path):
        path = _write_session(
            tmp_path, "session_a.jsonl", {"type": "session_start", "session_uuid": "a"}
        )
        spool.record_cooldown(path, "quota_exceeded", seconds=spool.QUOTA_COOLDOWN_S)
        client = FakeClient(uploads=[UploadResult(201, action="success", shot_count=1)])
        commands.cmd_push(_linked_config(), tmp_path, client, retry=True, out=lambda _m: None)
        assert client.uploaded == ["a"]

    def test_retry_all_leaves_pushed_sessions_alone(self, tmp_path):
        path = _write_session(
            tmp_path, "session_a.jsonl", {"type": "session_start", "session_uuid": "a"}
        )
        spool.mark_pushed(path, "a", 1)
        client = FakeClient(uploads=[])
        commands.cmd_push(_linked_config(), tmp_path, client, retry=True, out=lambda _m: None)
        assert client.uploaded == []
        assert spool.is_pushed(path)

    def test_retry_named_session_force_reuploads_pushed(self, tmp_path):
        path = _write_session(
            tmp_path, "session_20260527_x.jsonl", {"type": "session_start", "session_uuid": "a"}
        )
        spool.mark_pushed(path, "a", 0)  # previously "uploaded" with 0 shots
        client = FakeClient(uploads=[UploadResult(201, action="success", shot_count=5)])
        commands.cmd_push(
            _linked_config(), tmp_path, client, retry=True, session="20260527", out=lambda _m: None
        )
        assert client.uploaded == ["a"]
        assert spool.is_pushed(path)

    def test_retry_named_no_match_reports_and_uploads_nothing(self, tmp_path):
        path = _write_session(
            tmp_path, "session_a.jsonl", {"type": "session_start", "session_uuid": "a"}
        )
        spool.mark_pushed(path, "a", 1)
        client = FakeClient(uploads=[])
        out = []
        commands.cmd_push(
            _linked_config(), tmp_path, client, retry=True, session="nope", out=out.append
        )
        assert client.uploaded == []
        assert "no" in "\n".join(out).lower()

    def test_dry_run_retry_does_not_mutate_markers(self, tmp_path):
        """A targeted dry-run retry must only report: it skips the spool
        lock, so clearing markers — and the capture queue stored inside the
        .pushed marker — could race a concurrent real push."""
        path = _write_session(
            tmp_path,
            "session_20260527_x.jsonl",
            {"type": "session_start", "session_uuid": "a"},
        )
        spool.mark_pushed(path, "a", 1, captures=[{"path": "cap.l3", "shot_number": 1}])
        out = []
        commands.cmd_push(
            _linked_config(),
            tmp_path,
            FakeClient(),
            dry_run=True,
            retry=True,
            session="20260527",
            out=out.append,
        )
        # The .pushed marker and its capture queue survive untouched.
        assert spool.is_pushed(path)
        assert spool.pending_captures(path) == [{"path": "cap.l3", "shot_number": 1, "attempts": 0}]
        assert "would reset" in "\n".join(out)

    def test_dry_run_retry_previews_parked_session(self, tmp_path):
        """The preserved markers keep a parked session out of
        pending_sessions, but the real run (after clearing them) would
        upload it: the dry-run preview must carry the retry match into its
        in-memory selection instead of reporting "Nothing to upload."."""
        path = _write_session(
            tmp_path,
            "session_a.jsonl",
            {"type": "session_start", "session_uuid": "a"},
            {"type": "shot_detected", "ball_speed_mph": 90},
        )
        spool.mark_parked(path, reason="max_attempts", attempts=20, last_error="503")
        client = FakeClient()
        out = []
        commands.cmd_push(
            _linked_config(), tmp_path, client, dry_run=True, retry=True, out=out.append
        )

        printed = "\n".join(out)
        assert "would reset parked" in printed
        # The preview's describe line (filename -> session id), not just the
        # would-reset report.
        assert "session_a.jsonl  ->  session a" in printed
        assert "Nothing to upload." not in printed
        assert client.uploaded == []
        assert spool.is_parked(path)  # markers preserved

    def test_dry_run_retry_previews_pushed_session(self, tmp_path):
        """A targeted retry of an already-pushed session has the same blind
        spot: the preview shows what the real run would upload."""
        path = _write_session(
            tmp_path,
            "session_20260527_x.jsonl",
            {"type": "session_start", "session_uuid": "a"},
            {"type": "shot_detected", "ball_speed_mph": 90},
        )
        spool.mark_pushed(path, "a", 0)
        client = FakeClient()
        out = []
        commands.cmd_push(
            _linked_config(),
            tmp_path,
            client,
            dry_run=True,
            retry=True,
            session="20260527",
            out=out.append,
        )

        printed = "\n".join(out)
        assert "would reset pushed" in printed
        assert "session_20260527_x.jsonl  ->  session a" in printed
        assert "Nothing to upload." not in printed
        assert spool.is_pushed(path)  # markers preserved


class TestLink:
    def test_links_and_saves_config(self, tmp_path):
        config_path = tmp_path / "cloud.json"
        client = FakeClient(
            link_start=LinkStart("ABCD-2345", "poll-tok", 5, 900),
            polls=[
                LinkPoll("pending"),
                LinkPoll("linked", device_token="of_device_new", device_id="dev-99"),
            ],
        )
        out = []
        ok = commands.cmd_link(
            CloudConfig(endpoint="https://e.test"),
            config_path,
            client,
            device_name="garage pi",
            sleep=lambda _s: None,
            out=out.append,
        )
        assert ok is True
        saved = json.loads(config_path.read_text())
        assert saved["device_token"] == "of_device_new"
        assert saved["device_id"] == "dev-99"
        assert saved["enabled"] is True
        assert "ABCD-2345" in "\n".join(out)

    def test_expired_returns_false(self, tmp_path):
        client = FakeClient(
            link_start=LinkStart("ABCD-2345", "poll-tok", 5, 900),
            polls=[LinkPoll("expired")],
        )
        ok = commands.cmd_link(
            CloudConfig(endpoint="https://e.test"),
            tmp_path / "cloud.json",
            client,
            device_name="pi",
            sleep=lambda _s: None,
            out=lambda _m: None,
        )
        assert ok is False
        assert not (tmp_path / "cloud.json").exists()


class TestStatus:
    def test_reports_unlinked(self, tmp_path):
        out = []
        commands.cmd_status(CloudConfig(), tmp_path, out=out.append)
        assert "not linked" in "\n".join(out).lower()

    def test_reports_reachability_when_client_given(self, tmp_path):
        out = []
        client = FakeClient(healthy=False)
        result = commands.cmd_status(_linked_config(), tmp_path, client=client, out=out.append)
        assert result["online"] is False
        assert "unreachable" in "\n".join(out).lower()

    def test_flags_zero_shot_uploads_with_retry_hint(self, tmp_path):
        a = _write_session(tmp_path, "session_zero.jsonl", {"type": "session_start"})
        b = _write_session(tmp_path, "session_ok.jsonl", {"type": "session_start"})
        spool.mark_pushed(a, "id-a", 0)
        spool.mark_pushed(b, "id-b", 12)
        out = []
        result = commands.cmd_status(_linked_config(), tmp_path, out=out.append)
        text = "\n".join(out)
        assert "session_zero.jsonl" in text
        assert "--retry" in text
        assert "session_ok.jsonl" not in text  # healthy uploads aren't nagged
        assert result["zero_shot"] == ["session_zero.jsonl"]

    def test_reports_counts_and_parked(self, tmp_path):
        a = _write_session(tmp_path, "session_a.jsonl", {"type": "session_start"})
        b = _write_session(tmp_path, "session_b.jsonl", {"type": "session_start"})
        spool.mark_pushed(a, "id-a", 2)
        spool.mark_parked(b, reason="invalid_gzip", attempts=3, last_error="422")
        out = []
        commands.cmd_status(_linked_config(), tmp_path, out=out.append)
        text = "\n".join(out)
        assert "dev-1" in text
        assert "invalid_gzip" in text


class TestPushLock:
    """A real push holds the spool lock for its whole pass.

    Without it, a concurrent retry's marker clear + re-queue can interleave
    with the prune pass, and the prune deletes the session the retry just
    re-queued from its stale eligibility read.
    """

    def test_real_push_holds_the_lock_for_the_whole_pass(self, tmp_path, monkeypatch):
        events = []
        real_lock = spool.spool_lock

        @contextlib.contextmanager
        def tracked_lock(log_dir):
            events.append("enter")
            with real_lock(log_dir):
                events.append("hold")
                yield
                events.append("release")

        monkeypatch.setattr(spool, "spool_lock", tracked_lock)
        _write_session(tmp_path, "session_a.jsonl", {"type": "session_start"})
        client = FakeClient(
            uploads=[UploadResult(201, action="success", session_id="x", shot_count=1)]
        )
        result = commands.cmd_push(_linked_config(), tmp_path, client, out=lambda _msg: None)

        assert result["uploaded"] == 1
        assert events == ["enter", "hold", "release"]

    def test_dry_run_does_not_take_the_lock(self, tmp_path, monkeypatch):
        def never_taken(log_dir):
            raise AssertionError("dry run must not take the spool lock")
            yield  # pragma: no cover

        monkeypatch.setattr(spool, "spool_lock", never_taken)
        _write_session(tmp_path, "session_a.jsonl", {"type": "session_start"})
        client = FakeClient()
        result = commands.cmd_push(
            _linked_config(), tmp_path, client, dry_run=True, out=lambda _msg: None
        )

        assert result["dry_run"] is True
        assert client.uploaded == []
