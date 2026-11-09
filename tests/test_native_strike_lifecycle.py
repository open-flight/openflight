"""SYNTHETIC Claude S2b/S2c signals through native-trigger/monitor/server boundaries."""

import hashlib
import json
import threading
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from openflight import kiosk_extensions, server
from openflight.camera.native_fusion import (
    NativeCaptureMonitor,
    NativeFusionExtension,
    NativeFusionTrigger,
)
from openflight.rolling_buffer.processor import RollingBufferProcessor
from openflight.rolling_buffer.types import IQCapture
from tests import test_saved_fusion_publication as saved


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    yield from saved.pipeline.__wrapped__(tmp_path, monkeypatch)


def synthetic_capture(case):
    # Exact research S2b/S2c phase/noise construction; software evidence, not real hardware.
    processor = RollingBufferProcessor()
    t = np.arange(4096) / processor.SAMPLE_RATE
    speed = (
        np.where(t >= 0.010, 40.0, 0.0)
        if case == "steady40"
        else np.where(t < 0.02, 0, np.interp(t, [0.02, 0.07], [20, 70]))
    )
    phase = (
        2
        * np.pi
        * np.cumsum(2 * speed / processor.MPS_TO_MPH / processor.WAVELENGTH_M)
        / processor.SAMPLE_RATE
    )
    signal = 400 * (speed > 0) * np.exp(1j * phase)
    noise = np.random.default_rng(3).normal(0, 8, (2, len(t)))
    return IQCapture(
        0,
        0.068,
        np.round(2048 + signal.real + noise[0]).astype(int).tolist(),
        np.round(2048 + signal.imag + noise[1]).astype(int).tolist(),
        timestamp=1790301038.01,
        trigger_timestamp=1790301038.0,
        trigger_type="hardware",
        capture_id="synthetic-own-ops-1",
    )


def native_capture(
    pipeline,
    monkeypatch,
    capture,
    *,
    swap_iwr=False,
    with_camera=False,
    camera_fill=None,
    _owner=None,
):
    owner = _owner if _owner is not None else object.__new__(NativeFusionExtension)
    owner.association = {
        "event_id": "synthetic-event-1",
        "arm_id": "synthetic-arm-1",
        "host_boot": "synthetic-boot",
    }
    owner.attempt_lock = threading.Lock()
    owner.finished = threading.Event()
    owner.finished.set()
    owner.publishing = False
    owner.iwr_capture = pipeline.radars.get(1)
    owner.owned_iwr_sha256 = (
        hashlib.sha256(owner.iwr_capture.raw).hexdigest()
        if owner.iwr_capture and owner.iwr_capture.raw
        else None
    )
    if swap_iwr:
        changed = bytearray(owner.iwr_capture.raw)
        changed[-2] ^= 1
        owner.iwr_capture = replace(owner.iwr_capture, raw=bytes(changed))
        from openflight.iwr6843.dump import parse_dump

        parse_dump(owner.iwr_capture.raw)
        assert hashlib.sha256(owner.iwr_capture.raw).hexdigest() != owner.owned_iwr_sha256
    owner.camera_path = None
    adapter = object.__new__(NativeCaptureMonitor)
    adapter.owner = owner
    if server.iwr6843_runtime is not None:
        server.iwr6843_runtime.capture_monitor = adapter
    if with_camera:
        from tests import session_fixtures as signals

        own_camera = pipeline.cameras[1]
        if camera_fill is not None:
            path = own_camera.path / "frames.npz"
            with np.load(path, allow_pickle=False) as archive:
                arrays = {key: archive[key] for key in archive.files}
            arrays["frames"] = np.full_like(arrays["frames"], camera_fill)
            np.savez(path, **arrays)
        owner.camera_path = own_camera.path
        owner.association["camera_capture_sha256"] = hashlib.sha256(
            (own_camera.path / "frames.npz").read_bytes()
        ).hexdigest()
        owner.original_camera_match = lambda *_a, **_k: own_camera
        monkeypatch.setattr(
            server.camera_capture_runtime, "capture_for_shot", owner.camera_for_shot
        )
        monkeypatch.setattr(server, "camera_ball_box_px", signals.SETUP_BOX)
    else:
        monkeypatch.setattr(server, "camera_capture_runtime", None)
    owner.current_attempt = pipeline.run / "synthetic-native-attempt"
    owner.current_attempt.mkdir(exist_ok=True)
    states = []
    owner.files = SimpleNamespace(publish=lambda phase, **kw: states.append({"phase": phase, **kw}))
    remaining = [capture]

    def acquire(*_args):
        if remaining:
            return remaining.pop()
        pipeline.monitor._running = False
        return None

    owner.acquire = acquire
    trigger = NativeFusionTrigger(owner)
    trigger.reset = lambda: None
    pipeline.monitor.trigger = trigger
    pipeline.monitor.trigger_type = "hardware"
    if owner not in kiosk_extensions.registered():
        monkeypatch.setattr(
            kiosk_extensions, "_extensions", [*kiosk_extensions.registered(), owner]
        )
    pipeline.monitor._running = True
    pipeline.monitor._capture_loop()
    return pipeline.monitor._shots[-1], owner, states


@pytest.mark.parametrize("case", ["steady40", "plateau70"])
def test_false_native_candidates_retain_raw_without_accepted_publication(
    pipeline, monkeypatch, case
):
    pipeline.cameras.clear()
    pipeline.radars[1] = replace(pipeline.radars[1], raw=None, error="synthetic absent IWR")
    capture = synthetic_capture(case)
    processed = pipeline.monitor.processor.process_capture(capture)
    assert processed is not None
    assert processed.ball_speed_mph == pytest.approx(40 if case == "steady40" else 70, abs=1.5)
    if case == "plateau70":
        assert processed.club_speed_mph is not None
    shot, owner, states = native_capture(pipeline, monkeypatch, capture)
    saved.wait_pipeline()
    packets = pipeline.received()
    print(
        {
            "case": case,
            "history": len(pipeline.monitor.get_shots()),
            "accepted_packets": len(packets),
            "server_sim_dispatch_calls": pipeline.forwarded,
        }
    )
    assert pipeline.monitor.get_shots() == [], (
        "uncorroborated native capture entered accepted history"
    )
    assert pipeline.monitor.get_session_stats()["shot_count"] == 0
    assert packets == [] and pipeline.forwarded == []
    assert shot.strike_corroboration["status"] == "unconfirmed"
    assert owner.finished.is_set()
    assert states[-1]["phase"] == "next"
    events = [
        json.loads(line)
        for line in next(pipeline.run.glob("session_*.jsonl")).read_text().splitlines()
    ]
    raw = next(row for row in events if row["type"] == "rolling_buffer_capture")
    assert raw["i_samples"] == capture.i_samples and raw["q_samples"] == capture.q_samples
    assert not any(row["type"] == "shot_detected" for row in events)
    assert any(
        row["type"] == "capture_candidate"
        and row["strike_corroboration"]["status"] == "unconfirmed"
        for row in events
    )


def good_capture():
    from tests import session_fixtures as signals

    raw = signals.ops_capture(1)
    return IQCapture(
        raw["sample_time"],
        raw["trigger_time"],
        raw["i_samples"],
        raw["q_samples"],
        timestamp=1790301038.01,
        trigger_timestamp=1790301038.0,
        trigger_type="hardware",
        capture_id="synthetic-own-ops-1",
    )


def test_own_raw_iwr_track_corroborates_without_camera(pipeline, monkeypatch):
    shot, owner, _ = native_capture(pipeline, monkeypatch, good_capture())
    saved.wait_pipeline()
    print(shot.strike_corroboration)
    assert shot.strike_corroboration["status"] == "corroborated"
    assert (
        shot.strike_corroboration["evidence"][0]["ops_consistency"]["selection_used_ops"] is False
    )
    assert server.camera_capture_runtime is None
    assert pipeline.monitor.get_shots() == [shot]
    assert pipeline.monitor.get_session_stats()["shot_count"] == 1
    assert len(pipeline.received()) == 1 and pipeline.forwarded == [1]
    assert owner.finished.is_set()


def test_watchdog_freezes_native_capture_until_its_worker_releases_owned_data(
    pipeline, monkeypatch
):
    waiting, release = threading.Event(), threading.Event()
    original = server.iwr6843_runtime.process_shot

    def held_process(**kwargs):
        waiting.set()
        assert release.wait(15)
        return original(**kwargs)

    monkeypatch.setattr(server.iwr6843_runtime, "process_shot", held_process)
    try:
        shot, owner, states = native_capture(pipeline, monkeypatch, good_capture())
        assert waiting.wait(5)
        assert pipeline.monitor.get_shots() == [] and pipeline.received() == []
        assert pipeline.monitor.get_session_stats()["shot_count"] == 0
        assert owner.publishing and not owner.finished.is_set()
        saved.expire_enrichment(1)
        assert shot.strike_corroboration["status"] == "unconfirmed"
        assert not owner.finished.is_set() and states[-1]["phase"] == "processing"
        assert owner.iwr_capture is pipeline.radars[1]
        stop = threading.Event()
        stop.set()
        with pytest.raises(InterruptedError, match="stopped while fusion finished"):
            NativeFusionExtension.acquire(owner, None, None, stop, None)
        release.set()
        saved.wait_pipeline()
        assert owner.finished.is_set() and owner.iwr_capture is None
        assert shot.strike_corroboration["status"] == "unconfirmed"
        assert pipeline.monitor.get_shots() == [] and pipeline.received() == []
        assert pipeline.forwarded == []
        events = [
            json.loads(line)
            for line in next(pipeline.run.glob("session_*.jsonl")).read_text().splitlines()
        ]
        late = next(row for row in events if row.get("late_evidence_retained"))
        assert late["strike_corroboration"]["status"] == "unconfirmed"
        assert len(late["candidate"]["metrics"]) == 37 and late["candidate_evidence"]
    finally:
        release.set()
        saved.wait_pipeline()


@pytest.mark.parametrize(
    "failure",
    [
        "admission",
        "queue_full",
        "producer_error",
        "worker_unavailable",
        "no_runtime",
        "callback_error",
        "completion_record",
    ],
)
def test_terminal_native_failures_retain_and_complete_without_accepted_shot(
    pipeline, monkeypatch, failure
):
    if failure == "admission":
        monkeypatch.setattr(kiosk_extensions, "all_admit", lambda _shot: False)
    elif failure == "queue_full":
        import queue

        def full(*args, **kwargs):
            raise queue.Full()

        monkeypatch.setattr(server, "_defer_shot_enrichment", full)
    elif failure == "worker_unavailable":

        def unavailable(*args, **kwargs):
            raise RuntimeError("synthetic worker unavailable")

        monkeypatch.setattr(server, "_defer_shot_enrichment", unavailable)
    elif failure == "no_runtime":
        monkeypatch.setattr(server, "iwr6843_runtime", None)
    elif failure == "callback_error":
        monkeypatch.setattr(
            server,
            "get_profile_store",
            lambda: (_ for _ in ()).throw(ValueError("synthetic early callback failure")),
        )
    elif failure == "completion_record":
        from pathlib import Path

        original_write = Path.write_text

        def failed_record(path, *args, **kwargs):
            if path.name == "strike-corroboration.json":
                raise OSError("synthetic diagnostic write failure")
            return original_write(path, *args, **kwargs)

        monkeypatch.setattr(Path, "write_text", failed_record)
        pipeline.radars[1] = replace(pipeline.radars[1], raw=None, error="synthetic missing raw")
    else:

        def broken(*args, **kwargs):
            raise ValueError("synthetic producer failure")

        monkeypatch.setattr(server.iwr6843_runtime, "process_shot", broken)
    shot, owner, _ = native_capture(pipeline, monkeypatch, good_capture())
    saved.wait_pipeline()
    assert shot.strike_corroboration["status"] == "unconfirmed"
    assert owner.finished.is_set()
    assert pipeline.monitor.get_shots() == [] and pipeline.received() == []
    assert pipeline.forwarded == []


def test_changed_otherwise_valid_iwr_bytes_do_not_self_authorize(pipeline, monkeypatch):
    shot, owner, _ = native_capture(pipeline, monkeypatch, good_capture(), swap_iwr=True)
    saved.wait_pipeline()
    assert shot.strike_corroboration["status"] == "unconfirmed"
    assert shot.strike_corroboration["evidence"][0]["reason"] == "owned_iwr_digest_mismatch"
    assert owner.finished.is_set() and pipeline.forwarded == []


def test_corroboration_helper_failure_preserves_actual_iwr_metrics(pipeline, monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("synthetic evidence helper failure")

    monkeypatch.setattr(server, "iwr_strike_evidence", broken)
    shot, owner, _ = native_capture(pipeline, monkeypatch, good_capture())
    saved.wait_pipeline()
    assert shot.launch_angle_vertical is not None
    assert shot.iwr6843_ball_range_evidence is not None
    assert shot.strike_corroboration["status"] == "unconfirmed"
    assert "strike_evidence" in shot.stage_errors
    assert owner.finished.is_set() and pipeline.forwarded == []


@pytest.mark.parametrize("with_iwr", [True, False])
def test_fresh_fullshot_recomputes_native_decision_and_preserves_metric_records(tmp_path, with_iwr):
    from scripts.analysis import analyze_tester_session as runner, replay_raw_fusion
    from tests.test_full_shot_replay import prepared_signals

    root, session = prepared_signals(tmp_path)
    args = runner._replay_args(session, 1, root)
    args.camera, args.iwr = False, with_iwr
    baseline = replay_raw_fusion.replay(args)["stages"]["full_shot"]
    events = [json.loads(line) for line in session.read_text().splitlines()]
    events[0]["config"]["native_sensor_timing"] = {"enabled": True}
    next(row for row in events if row["type"] == "shot_detected")["strike_corroboration"] = {
        "status": "corroborated",
        "reason": "recorded_bogus_acceptance",
    }
    session.write_text("".join(json.dumps(row) + "\n" for row in events))
    fresh = replay_raw_fusion.replay(args)["stages"]["full_shot"]
    assert len(fresh["metrics"]) == 37 and fresh["metrics"] == baseline["metrics"]
    assert fresh["strike_corroboration"]["status"] == (
        "corroborated" if with_iwr else "unconfirmed"
    )
    assert fresh["strike_corroboration"]["reason"] != "recorded_bogus_acceptance"


@pytest.mark.parametrize("contract", [None, {}, {"status": "corroborated"}, "malformed"])
def test_native_missing_or_malformed_contract_cannot_bypass_dispatch_boundaries(
    monkeypatch, contract
):
    from openflight.sim.resolver import resolve_shot
    from openflight.sim.types import IncompleteShotError, PlayerState
    from tests.test_sim_resolver import _MEASURED, _shot

    shot = _shot(**_MEASURED)
    assert resolve_shot(shot, PlayerState()).ball_speed_mph > 0
    shot.native_strike_required, shot.strike_corroboration = True, contract
    with pytest.raises(IncompleteShotError, match="unconfirmed"):
        resolve_shot(shot, PlayerState())

    def forbidden(*args, **kwargs):
        raise AssertionError("native unconfirmed reached dispatch")

    monkeypatch.setattr(server, "resolve_shot", forbidden)
    monkeypatch.setattr(server, "_emit_shot_payload", forbidden)
    server._forward_shot_to_simulators(shot)
    assert server.publish_shot_update(shot, update={}, session_uuid=None) is False


def test_session_reset_unmatched_old_worker_terminalizes_without_republishing(
    pipeline, monkeypatch
):
    waiting, release = threading.Event(), threading.Event()
    original = server.iwr6843_runtime.process_shot

    def held_process(**kwargs):
        waiting.set()
        assert release.wait(15)
        return original(**kwargs)

    monkeypatch.setattr(server.iwr6843_runtime, "process_shot", held_process)
    try:
        shot, owner, _ = native_capture(pipeline, monkeypatch, good_capture())
        assert waiting.wait(5)
        server._reset_shot_sequence()
        assert not owner.finished.is_set()
        release.set()
        saved.wait_pipeline()
        assert shot.strike_corroboration["status"] == "unconfirmed"
        assert shot.strike_corroboration["reason"] == "late_result_unmatched"
        assert owner.finished.is_set()
        assert pipeline.forwarded == [] and pipeline.received() == []
    finally:
        release.set()
        saved.wait_pipeline()


@pytest.mark.parametrize("fill", [None, 0, 255])
def test_camera_requires_actual_rest_and_departing_pixels_when_iwr_support_unavailable(
    pipeline, monkeypatch, fill
):
    monkeypatch.setattr(
        server,
        "iwr_strike_evidence",
        lambda *_a: {"status": "unavailable", "reason": "synthetic IWR support unavailable"},
    )
    shot, owner, _ = native_capture(
        pipeline, monkeypatch, good_capture(), with_camera=True, camera_fill=fill
    )
    saved.wait_pipeline()
    expected = "corroborated" if fill is None else "unconfirmed"
    assert shot.strike_corroboration["status"] == expected, shot.strike_corroboration
    assert len(pipeline.received()) == (1 if fill is None else 0)
    assert pipeline.forwarded == ([1] if fill is None else [])
    assert owner.finished.is_set()
    if fill is None:
        evidence = shot.strike_corroboration["evidence"][-1]
        assert evidence["kind"] == "camera_rest_departure_track"
        assert len(evidence["track"]) >= 3 and evidence["model_contact_used"] is False


def test_camera_proof_failure_does_not_veto_valid_owned_iwr_track(pipeline, monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("synthetic camera proof helper failure")

    monkeypatch.setattr(server, "_camera_strike_evidence", broken)
    shot, owner, _ = native_capture(pipeline, monkeypatch, good_capture())
    saved.wait_pipeline()
    assert shot.strike_corroboration["status"] == "corroborated"
    assert shot.launch_angle_vertical is not None and "strike_camera_evidence" in shot.stage_errors
    assert owner.finished.is_set() and pipeline.forwarded == [1]


def test_unconfirmed_native_completion_releases_only_the_cached_consumer_entry(
    pipeline, monkeypatch
):
    from openflight.camera.impact_live import ImpactLiveExtension

    jobs = []
    runner = SimpleNamespace(submit=jobs.append, stop=lambda: None)
    impact = ImpactLiveExtension(runner_factory=lambda _: runner)
    impact.enabled = True
    impact.session_start_config({"golfer": {"handed": "RH"}})
    monkeypatch.setattr(kiosk_extensions, "_extensions", [*kiosk_extensions.registered(), impact])
    monkeypatch.setattr(server, "iwr_strike_evidence", lambda *_a: {"status": "unavailable"})
    try:
        shot, owner, _ = native_capture(
            pipeline, monkeypatch, good_capture(), with_camera=True, camera_fill=0
        )
        saved.wait_pipeline()
        assert shot.strike_corroboration["status"] == "unconfirmed" and owner.finished.is_set()
        assert jobs == []
        assert not impact._clips, "terminal unconfirmed capture left a live consumer entry"
        assert (pipeline.cameras[1].path / "frames.npz").exists()
    finally:
        impact.on_shutdown()


def test_plain_legacy_capture_keeps_existing_admission_and_initial_publication(pipeline):
    shot = pipeline.capture(1)
    saved.wait_pipeline()
    assert shot.native_strike_required is False and shot.strike_corroboration is None
    assert len(pipeline.received()) == 2 and pipeline.forwarded == [1]
    assert pipeline.monitor.get_session_stats()["shot_count"] == 1
