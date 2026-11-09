"""Exact binary witnesses and mixed attempts remain portable and component-local."""

import base64
import hashlib
import json
import shutil
import struct
import zlib
from dataclasses import asdict

import pytest

from openflight.native_timing_coverage import native_run_coverage, selected_native_coverage
from tests.test_normal_slot_clock import packet, wire_fixture


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def fixture(run, *, manual=False):
    folder = run / "native-sync/owner/attempt-001"
    folder.mkdir(parents=True)
    words, rows, raw, result, expected = wire_fixture(manual=manual)
    (folder / "iwr-dump.bin").write_bytes(raw)
    (folder / "iwr-slot-clock.bin").write_bytes(packet(words, rows))
    write(
        folder / "iwr-slot-clock.json",
        {
            "expected_capture": asdict(expected),
            "package_binding": {"source_fingerprint": expected.build, "boot": expected.boot},
        },
    )
    association = {
        "event_id": "event",
        "arm_id": "arm",
        "host_boot": "host-boot",
        "iwr_shot_id": 7,
        "iwr_generation": 5,
        "iwr_raw_sha256": hashlib.sha256(raw).hexdigest(),
    }
    payload = {
        "status": "partial",
        "iwr_raw": {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()},
    }
    if manual:
        payload["control_type"] = "manual_forced_snapshot"
    else:
        (folder / "iwr-result.bin").write_bytes(result)
        values = [
            1,
            2,
            0xAABBCCDD,
            0xEEFF0011,
            3,
            7,
            5,
            123,
            2,
            2,
            100,
            91,
            200,
            220,
            800,
            200_000_000,
            7,
            0,
            zlib.crc32(result),
        ]
        clock = struct.pack("<4s19I", b"OFR1", *values)
        clock += struct.pack("<I", zlib.crc32(clock))
        (folder / "iwr-clock.bin").write_bytes(clock)
        names = (
            "request_hi request_lo boot_hi boot_lo sequence shot_id generation impact_us "
            "impact_frame anchor_epoch anchor_us frame_sequence start_tick done_tick "
            "snapshot_tick tick_hz flags missed_starts result_crc32"
        ).split()
        record = dict(zip(names, values, strict=True))
        write(
            folder / "iwr-held.json",
            {
                "record": record,
                "host_boot": "host-boot",
                "packet_b64": base64.b64encode(clock).decode(),
                "result_b64": base64.b64encode(result).decode(),
            },
        )
        payload.update(
            iwr_shot_id=7,
            iwr_generation=5,
            iwr_trigger_observation={"expected_shot_id": 7, "expected_generation": 5},
        )
        write(folder / "fusion-association.json", association)
    write(folder / "RESULT.json", payload)
    return folder, association


def test_native_slot_and_decision_decode_without_sensor_epoch_or_neighbor_join(tmp_path):
    folder, _ = fixture(tmp_path / "source")
    empty = folder.parent / "attempt-002"
    write(empty / "RESULT.json", {"status": "timeout"})
    relocated = tmp_path / "relocated"
    shutil.copytree(tmp_path / "source", relocated)
    shutil.rmtree(tmp_path / "source")
    report = native_run_coverage(relocated)
    first, second = report["attempts"]
    assert first["components"]["iwr"]["status"] == "available"
    assert first["components"]["iwr"]["slot_clock"]["rows"][2]["frame_isr_sequence"] == 95
    assert first["components"]["iwr"]["decision_clock"]["record"]["impact_us"] == 123
    assert first["physical_impact_epoch"] is None and first["cross_sensor_offset_ns"] is None
    assert first["useful_precontact_coverage"]["status"] == "unavailable"
    assert second["components"]["iwr"]["status"] == "unavailable"
    assert second["components"]["camera"]["status"] == "unavailable"


@pytest.mark.parametrize(
    "name", ["iwr-dump.bin", "iwr-slot-clock.bin", "iwr-result.bin", "iwr-clock.bin"]
)
def test_corrupt_own_binary_refuses_iwr_without_borrowing_other_attempt(tmp_path, name):
    folder, _ = fixture(tmp_path)
    path = folder / name
    raw = path.read_bytes()
    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    item = native_run_coverage(tmp_path)["attempts"][0]
    assert item["components"]["iwr"]["status"] == "refused"
    assert item["components"]["camera"]["status"] == "unavailable"


def test_manual_slot_has_no_native_decision_or_contact_claim(tmp_path):
    fixture(tmp_path, manual=True)
    item = native_run_coverage(tmp_path)["attempts"][0]
    assert item["acquisition_kind"] == "manual_forced_snapshot"
    assert item["components"]["iwr"]["status"] == "available"
    assert item["components"]["iwr"]["decision_clock"]["status"] == "unavailable"
    assert item["physical_timing_qualified"] is False


def test_selected_event_join_requires_original_raw_hash_and_exact_candidate(tmp_path):
    folder, bound = fixture(tmp_path)
    events = [
        {"type": "session_start", "session_uuid": "session"},
        {"type": "iwr6843_capture", "shot_number": 1, "capture_path": str(folder / "iwr-dump.bin")},
        {"type": "shot_detected", "shot_number": 1, "native_sensor_timing": bound},
    ]
    report = {"shot_number": 1, "session_uuid": "session"}
    assert selected_native_coverage(events, report, tmp_path)["status"] == "reported"
    events[-1]["native_sensor_timing"] = {**bound, "event_id": "neighbor"}
    assert selected_native_coverage(events, report, tmp_path)["status"] == "refused"


def test_timing_ledger_joins_exact_native_journal_instead_of_placeholder(tmp_path):
    from openflight.timing_coverage import timing_coverage_report

    folder, bound = fixture(tmp_path)
    events = [
        {"type": "session_start", "session_uuid": "session"},
        {"type": "iwr6843_capture", "shot_number": 1, "capture_path": str(folder / "iwr-dump.bin")},
        {"type": "shot_detected", "shot_number": 1, "native_sensor_timing": bound},
    ]
    report = {"shot_number": 1, "session_uuid": "session"}
    ledger = timing_coverage_report(events, report, native_run_root=tmp_path)
    joined = ledger["native_journal_join"]
    assert joined["components"]["iwr"]["status"] == "available"
    assert joined["selected_session_uuid"] == "session"
    assert (
        joined["input_sha256"]["native-sync/owner/attempt-001/iwr-dump.bin"]
        == bound["iwr_raw_sha256"]
    )
    assert ledger["physical_impact_epoch"] is None and ledger["cross_sensor_offset_ns"] is None


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "foreign_camera",
        "corrupt_camera",
        "empty_camera",
        "wrong_arm",
        "wrong_boot",
        "long_decimal_clock",
    ],
)
def test_manual_producer_actual_camera_and_ops_witnesses_are_component_local(
    tmp_path, monkeypatch, fault
):
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts/hardware-test"))
    from test_manual_sensor_control import Collector, FakeRig, SessionFiles, manual_attempt

    run = tmp_path / "source"
    folder = run / "native-sync/owner/attempt-001"
    folder.parent.mkdir(parents=True)

    class DecimalRig(FakeRig):
        def prepare(self):
            super().prepare()
            path = self.folder / "ops-response.raw"
            raw = path.read_bytes().replace(b'"10.000"', b"10.000000000000000000000000000000001")
            path.write_bytes(raw)
            self.radar.last_hardware_capture_evidence.update(
                raw_capture_base64=base64.b64encode(raw).decode(),
                raw_sha256=hashlib.sha256(raw).hexdigest(),
                raw_bytes_received=len(raw),
            )

    rig = (DecimalRig if fault == "long_decimal_clock" else FakeRig)(folder / "ops-camera")
    result = manual_attempt(
        Collector(rig.actions),
        SessionFiles(folder.parent, cooperative=True),
        folder,
        rig=rig,
        sleep=lambda _: None,
    )
    # Fake hardware leaves the same writer-shaped evidence that RigControl emits.
    radar = folder / "ops-camera"
    (radar / "ops.jsonl").write_text(json.dumps(rig.radar.last_hardware_capture_evidence) + "\n")
    (radar / "ops-summary.jsonl").write_text(
        json.dumps(result["ops_camera_control"]["ops_summary"]) + "\n"
    )
    if fault in ("foreign_camera", "wrong_boot"):
        path = radar / "camera/clip-1/metadata.json"
        metadata = json.loads(path.read_text())
        metadata["trigger_clocks"]["capture_request"][
            "event_id" if fault == "foreign_camera" else "boot_id"
        ] = "other"
        write(path, metadata)
    elif fault == "corrupt_camera":
        (radar / "camera/clip-1/frames.npz").write_bytes(b"corrupt")
    elif fault == "empty_camera":
        import numpy as np

        np.savez(radar / "camera/clip-1/frames.npz", frames=np.zeros((0, 2, 2), dtype=np.uint8))
    elif fault == "wrong_arm":
        (radar / "ops-control.jsonl").write_text(json.dumps({"arm_id": "neighbor"}) + "\n")
    relocated = tmp_path / "relocated"
    shutil.copytree(run, relocated)
    shutil.rmtree(run)
    report = native_run_coverage(relocated)
    item = report["attempts"][0]
    assert item["components"]["iwr"]["status"] == "unavailable"
    assert item["components"]["ops"]["status"] == (
        "refused" if fault == "wrong_arm" else "available"
    )
    camera = item["components"]["camera"]
    assert camera["status"] == (
        "refused"
        if fault in {"foreign_camera", "corrupt_camera", "empty_camera", "wrong_boot"}
        else "available"
    )
    if fault in {None, "long_decimal_clock"}:
        assert camera["clocks_and_controls"]["sensor_timestamp_ns"] == [1, 2, 3]
        assert camera["optical_exposure_phase"] is None
