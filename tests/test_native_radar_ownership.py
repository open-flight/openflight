"""Camera loss does not erase independently authenticated software ownership."""

import base64
import hashlib
import json
import threading
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from openflight.camera import native_fusion, trigger_policy
from openflight.capture_trigger import CaptureRequest
from openflight.rolling_buffer.processor import RollingBufferProcessor
from tests.test_native_fusion import TIMING, bundle


@pytest.fixture(autouse=True)
def native_helpers(monkeypatch):
    monkeypatch.syspath_prepend(
        str(native_fusion.Path(__file__).resolve().parents[1] / "scripts/hardware-test")
    )


def radar_bundle(tmp_path):
    folder, result, _camera = bundle(tmp_path)
    (_camera / "metadata.json").unlink()
    (_camera / "frames.npz").unlink()
    _camera.rmdir()
    result.update(
        status="partial",
        finished_mono_ns=1000,
        ops_capture_observed=True,
        ops_capture_requested=True,
        iwr_trigger_source="firmware_self_trigger",
        ops_trigger_source="iwr_request",
        sound_gpio_used=False,
        iwr_forced_capture=False,
        iwr_lifecycle={"stop_verified": True},
    )
    result["camera"] = {"status": "missing_or_ambiguous", "clips": [], "errors": []}
    result["iwr_raw"]["transfer_timing"] = asdict(TIMING)
    result["iwr_trigger_observation"].update(
        schema="openflight.iwr-trigger-observation.v1",
        notice_source="triggered_line",
        host_received_mono_ns=92,
        exchange_index=0,
        notice_read_index=0,
        stats_exchange={"before_ns": 80, "write_return_ns": 81, "cli_ready_ns": 85},
        capture_active_in_status=True,
        device_timestamp=None,
        physical_timing_qualified=False,
    )
    (folder / "trigger-policy.json").write_text(json.dumps(trigger_policy.snapshot("iwr_led")))
    (folder / "iwr-trigger-observation.json").write_text(
        json.dumps(result["iwr_trigger_observation"])
    )
    root = folder / "ops-camera"
    request = json.loads((root / "routing.jsonl").read_text())["request"]
    request.update(source="ops_requested_capture", received_mono_ns=110)
    request["kernel_mono_interval_ns"] = tuple(request["kernel_mono_interval_ns"])
    request = CaptureRequest(**request).to_dict()
    (root / "routing.jsonl").write_text(
        json.dumps(
            {
                "status": "dispatched",
                "request": request,
                "consumers": {"camera": {"status": "accepted"}},
            }
        )
        + "\n"
    )
    (root / "RESULT.json").write_text(
        json.dumps(
            {
                "host_boot": "boot",
                "arm_id": "arm",
                "acquisition_mode": "iwr_request",
                "ops_capture_origin": "iwr_request",
                "ops_capture_observed": True,
                "ops_software_capture_requested": True,
                "status": "complete",
                "errors": [],
                "pre_trigger_segments": 16,
            }
        )
    )
    controls = [
        {"type": "arm_completed", "arm_id": "arm", "mono_ns": 91},
        {
            "type": "iwr_capture_request",
            "acquisition_mode": "iwr_request",
            "outcome": "requested",
            "mono_ns": 93,
            "arm_id": "arm",
            "iwr_notice": result["iwr_trigger_observation"],
        },
    ]
    (root / "ops-control.jsonl").write_text("".join(json.dumps(row) + "\n" for row in controls))
    raw = "\n".join(
        json.dumps({key: value})
        for key, value in {
            "sample_time": 1.0,
            "trigger_time": 1.0256,
            "I": [2048] * 4096,
            "Q": [2048] * 4096,
        }.items()
    ).encode("ascii")
    (root / "ops-response.raw").write_bytes(raw)
    command = {
        "started_mono_ns": 95,
        "write_return_mono_ns": 110,
        "flush_return_mono_ns": 115,
        "bytes_written": 3,
        "error": None,
    }
    evidence = {
        "type": "ops_capture_evidence",
        "schema": "openflight.ops-capture-evidence.v1",
        "capture_id": "capture",
        "boot_id": "boot",
        "armed_mono_ns": 92,
        "dump_start_mono_ns": 125,
        "response_completed_mono_ns": 130,
        "outcome": "capture",
        "error": None,
        "evidence_issues": [],
        "notifications": [],
        "software_trigger_command": command,
        "raw_capture_base64": base64.b64encode(raw).decode(),
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "raw_bytes_received": len(raw),
    }
    (root / "ops.jsonl").write_text(json.dumps(evidence) + "\n")
    (root / "ops-serial.jsonl").write_text(
        json.dumps(
            {
                "type": "write",
                "before_ns": 96,
                "after_ns": 109,
                "bytes_base64": base64.b64encode(b"S!\r").decode(),
                "written_bytes": 3,
            }
        )
        + "\n"
    )
    return folder, result


def acquire(tmp_path, result, policy="iwr_led"):
    owner = object.__new__(native_fusion.NativeFusionExtension)
    owner.attempt_lock = threading.Lock()
    owner.publishing, owner.sequence = False, 0
    owner.collector, owner.camera = object(), object()
    owner.policy = trigger_policy.snapshot(policy)
    owner.files = SimpleNamespace(
        folder=tmp_path,
        command=lambda: "next",
        publish=lambda *_a, **_kw: None,
        cancelled=lambda: False,
    )
    owner.tools = SimpleNamespace(attempt=lambda *_a, **_kw: result)
    capture = owner.acquire(None, RollingBufferProcessor(), threading.Event(), None)
    return owner, capture


def test_iwr_led_camera_only_loss_retains_owned_radar_without_impact_epoch(tmp_path):
    folder, result = radar_bundle(tmp_path)
    owner, capture = acquire(tmp_path, result)
    assert capture.num_samples == 4096
    assert owner.iwr_capture is not None
    assert owner.iwr_capture.trigger_timestamp == 12.0
    assert owner.camera_path is None and owner.trigger_evidence is None
    assert owner.association["status"] == "experimental_radar_candidate"
    assert owner.association["impact_mono_interval_ns"] is None
    assert owner.association["physical_timing_qualified"] is False
    decision = json.loads((folder / "policy-decision.json").read_text())
    assert decision["publication_allowed"] and not decision["confirmed"]


def test_request_log_can_follow_write_start_and_gpio_can_precede_write_return(tmp_path):
    folder, result = radar_bundle(tmp_path)
    path = folder / "ops-camera/ops-control.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    rows[-1]["mono_ns"] = 900
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    owner, _capture = acquire(tmp_path, result)
    assert owner.iwr_capture is not None


def test_verified_bytes_are_frozen_before_ops_parsing(tmp_path, monkeypatch):
    folder, result = radar_bundle(tmp_path)
    original = native_fusion.bind_radar_attempt

    def changed_after_validation(*args):
        candidate = original(*args)
        (folder / "iwr-dump.bin").write_bytes(b"changed after verification")
        (folder / "ops-camera/ops-response.raw").write_bytes(b"changed after verification")
        return candidate

    monkeypatch.setattr(native_fusion, "bind_radar_attempt", changed_after_validation)
    owner, capture = acquire(tmp_path, result)
    assert capture.num_samples == 4096
    assert owner.iwr_capture.raw == b"original IWR bytes"


@pytest.mark.parametrize("policy", ["independent", "ops_led", "hybrid"])
def test_other_policies_keep_existing_camera_loss_behavior(tmp_path, policy):
    _folder, result = radar_bundle(tmp_path)
    owner, capture = acquire(tmp_path, result, policy)
    assert (capture is None) == (policy == "hybrid")
    assert owner.iwr_capture is None


@pytest.mark.parametrize("component", ["camera-clock", "capture-routing"])
def test_saved_camera_only_errors_do_not_erase_causal_radar_ownership(tmp_path, component):
    folder, result = radar_bundle(tmp_path)
    path = folder / "ops-camera/RESULT.json"
    rig = json.loads(path.read_text())
    rig.update(
        status="failed",
        errors=[
            {
                "component": component,
                "error": "camera unavailable",
                "event_id": "event",
                "consumers": {"camera": {"status": "rejected"}},
            }
        ],
    )
    path.write_text(json.dumps(rig))
    if component == "capture-routing":
        route = folder / "ops-camera/routing.jsonl"
        row = json.loads(route.read_text())
        row["consumers"] = {"camera": {"status": "rejected"}}
        route.write_text(json.dumps(row) + "\n")
    result["companion_error"] = "RuntimeError('joint companion failed; original evidence retained')"
    owner, _capture = acquire(tmp_path, result)
    assert owner.iwr_capture is not None


@pytest.mark.parametrize(
    "fault",
    [
        "raw_iwr",
        "notice_generation",
        "notice_file",
        "boot",
        "arm",
        "origin",
        "ops_error",
        "gpio_error",
        "worker_error",
        "lifecycle",
        "aborted",
        "stop_error",
        "raw_ops",
        "ops_digest",
        "ops_duplicate",
        "route_duplicate",
        "request_duplicate",
        "request_notice",
        "write_duplicate",
        "write_partial",
        "command_error",
        "notification",
        "pulse_duplicate",
        "bad_wall",
        "wrong_event",
        "missing_evidence",
        "request_raced",
        "forced_iwr",
        "split",
        "arm_command_error",
        "other_boot",
        "extra_route",
        "malformed_rig",
        "malformed_rows",
        "request_clock",
        "extra_pulse",
        "iwr_timing",
        "bad_errors",
        "bad_held",
        "gpio_boot",
        "ops_boot",
    ],
)
def test_incomplete_or_ambiguous_proofs_stay_ops_only(tmp_path, fault):
    folder, result = radar_bundle(tmp_path)
    radar = folder / "ops-camera"

    def change(name, edit):
        path = radar / name
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        edit(rows)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    if fault == "raw_iwr":
        (folder / "iwr-dump.bin").write_bytes(b"changed")
    elif fault == "notice_generation":
        result["iwr_trigger_observation"]["expected_generation"] += 1
    elif fault == "notice_file":
        (folder / "iwr-trigger-observation.json").write_text("{}")
    elif fault in {"boot", "arm", "origin"}:
        change(
            "RESULT.json",
            lambda rows: rows[0].update(
                {
                    {"boot": "host_boot", "arm": "arm_id", "origin": "ops_capture_origin"}[
                        fault
                    ]: "other"
                }
            ),
        )
    elif fault in {"ops_error", "gpio_error", "worker_error"}:
        change(
            "RESULT.json",
            lambda rows: rows[0].update(
                status="failed", errors=[{"component": fault, "error": "failure"}]
            ),
        )
        result["companion_error"] = (
            "RuntimeError('joint companion failed; original evidence retained')"
        )
    elif fault == "lifecycle":
        result["iwr_lifecycle"]["stop_verified"] = False
    elif fault in {"aborted", "stop_error"}:
        result[fault] = True
    elif fault == "raw_ops":
        path = radar / "ops-response.raw"
        path.write_bytes(path.read_bytes().replace(b"2048", b"2047", 1))
    elif fault == "ops_digest":
        change("ops.jsonl", lambda rows: rows[0].update(raw_sha256="0" * 64))
    elif fault in {"ops_duplicate", "route_duplicate", "request_duplicate", "write_duplicate"}:
        name = {
            "ops_duplicate": "ops.jsonl",
            "route_duplicate": "routing.jsonl",
            "request_duplicate": "ops-control.jsonl",
            "write_duplicate": "ops-serial.jsonl",
        }[fault]
        change(name, lambda rows: rows.append(rows[-1]))
    elif fault == "request_notice":
        change("ops-control.jsonl", lambda rows: rows[-1].update(iwr_notice={}))
    elif fault == "write_partial":
        change("ops-serial.jsonl", lambda rows: rows[0].update(written_bytes=2))
    elif fault == "command_error":
        change("ops.jsonl", lambda rows: rows[0]["software_trigger_command"].update(error="failed"))
    elif fault == "notification":
        change("ops.jsonl", lambda rows: rows[0].update(notifications=[{}]))
    elif fault == "pulse_duplicate":
        change("gpio.jsonl", lambda rows: rows.insert(-1, rows[-2]))
    elif fault in {"bad_wall", "wrong_event"}:
        change(
            "routing.jsonl",
            lambda rows: rows[0]["request"].update(
                {"observer_wall_s": float("nan")}
                if fault == "bad_wall"
                else {"kernel_mono_interval_ns": [101, 101]}
            ),
        )
    elif fault == "missing_evidence":
        (radar / "ops.jsonl").unlink()
    elif fault == "request_raced":
        change("ops-control.jsonl", lambda rows: rows[-1].update(mono_ns=2000))
    elif fault == "forced_iwr":
        result["iwr_forced_capture"] = True
    elif fault == "split":
        change("RESULT.json", lambda rows: rows[0].update(pre_trigger_segments=26))
    elif fault == "arm_command_error":
        change("ops.jsonl", lambda rows: rows[0].update(arm_command_error="failed"))
    elif fault == "other_boot":
        change("ops.jsonl", lambda rows: rows[0].update(boot_id="other"))
        change("gpio.jsonl", lambda rows: rows[0].update(boot_id="other"))
    elif fault == "extra_route":
        change("routing.jsonl", lambda rows: rows.append({"status": "duplicate_event"}))
    elif fault == "malformed_rig":
        (radar / "RESULT.json").write_text("[]")
    elif fault == "malformed_rows":
        (radar / "routing.jsonl").write_text("[]\n")
    elif fault == "request_clock":
        change(
            "routing.jsonl", lambda rows: rows[0]["request"].update(event_clock="CLOCK_REALTIME")
        )
    elif fault == "extra_pulse":
        from tests.test_ops_sync import recording

        edges = recording(((100, "rising"), (120, "falling"), (200, "rising"), (220, "falling")))
        edges[0].update(boot_id="boot", mono_ns=90)
        (radar / "gpio.jsonl").write_text("".join(json.dumps(row) + "\n" for row in edges))
    elif fault == "iwr_timing":
        result["iwr_raw"]["transfer_timing"]["cli_ready_ns"] = None
    elif fault == "bad_errors":
        change("RESULT.json", lambda rows: rows[0].update(errors=[None]))
    elif fault == "bad_held":
        (folder / "iwr-held.json").write_text("[]")
    elif fault == "gpio_boot":
        change("gpio.jsonl", lambda rows: rows[0].update(boot_id="other"))
    elif fault == "ops_boot":
        change("ops.jsonl", lambda rows: rows[0].update(boot_id="other"))
    owner, capture = acquire(tmp_path, result)
    assert capture is not None and owner.iwr_capture is None
    assert owner.association["status"] == "unpaired_ops_only"
    assert owner.association["radar_ownership_refusal"]


def test_camera_loss_without_causal_proof_is_explicitly_refused(tmp_path):
    folder, result, _camera = bundle(tmp_path)
    result.update(status="partial", finished_mono_ns=1000, ops_capture_observed=True)
    result["camera"] = {"status": "missing_or_ambiguous", "clips": [], "errors": []}
    with pytest.raises(ValueError, match="IWR-led"):
        native_fusion.bind_radar_attempt(folder, result)
    assert not (folder / "fusion-association.json").exists()


def test_camera_loss_never_makes_generic_partial_attempt_eligible(tmp_path):
    folder, result, _camera = bundle(tmp_path)
    result.update(
        status="partial",
        finished_mono_ns=1000,
        error="IWR lifecycle failed",
        ops_capture_observed=True,
    )
    result["camera"] = {"status": "missing_or_ambiguous", "clips": [], "errors": []}
    (folder / "trigger-policy.json").write_text(json.dumps(trigger_policy.snapshot("iwr_led")))
    with pytest.raises(ValueError, match="incomplete"):
        native_fusion.bind_radar_attempt(folder, result)


@pytest.mark.parametrize("field", ["iwr_lifecycle", "camera", "iwr_raw", "iwr_trigger_observation"])
def test_malformed_attempt_components_record_refusal(tmp_path, field):
    _folder, result = radar_bundle(tmp_path)
    result[field] = None
    owner, capture = acquire(tmp_path, result)
    assert capture is not None and owner.iwr_capture is None
    assert owner.association["radar_ownership_refusal"]


@pytest.mark.parametrize("field", ["notifications", "evidence_issues"])
def test_missing_clean_evidence_lists_are_not_assumed_clean(tmp_path, field):
    folder, result = radar_bundle(tmp_path)
    path = folder / "ops-camera/ops.jsonl"
    row = json.loads(path.read_text())
    del row[field]
    path.write_text(json.dumps(row) + "\n")
    owner, _capture = acquire(tmp_path, result)
    assert owner.iwr_capture is None


def test_camera_error_must_match_saved_routing_outcome(tmp_path):
    folder, result = radar_bundle(tmp_path)
    path = folder / "ops-camera/RESULT.json"
    rig = json.loads(path.read_text())
    rig.update(
        status="failed",
        errors=[
            {
                "component": "capture-routing",
                "event_id": "event",
                "consumers": {"camera": {"status": "rejected"}},
            }
        ],
    )
    path.write_text(json.dumps(rig))
    result["companion_error"] = "RuntimeError('joint companion failed; original evidence retained')"
    owner, _capture = acquire(tmp_path, result)
    assert owner.iwr_capture is None
