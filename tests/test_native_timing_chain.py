"""Own software epochs, raw probes and conditional bounds; no physical phase invented."""

import base64
import importlib.util
import json
import struct
import zlib
from pathlib import Path

import pytest

from openflight.iwr6843.clock_mapping import ProbeObservation, ProbeReply, map_tick
from openflight.native_timing_chain import attempt_chain
from openflight.native_timing_coverage import native_run_coverage
from tests.test_native_timing_coverage import fixture, write
from tests.test_normal_slot_clock import packet, wire_fixture


def timed_fixture(root):
    folder, association = fixture(root)
    words, rows, _, _, _ = wire_fixture()
    for row, tick, epoch in zip(rows, (200000000, 200600000, 205200000), (1, 2, 6), strict=True):
        row[6:10] = [epoch, tick, tick + 20000, tick + 30000]
    words[11] = 215000000
    words[28:33] = [204600000, 204601000, 204602000, 204603000, 204604000]
    words[35:37] = [216000000, 217000000]
    original = bytearray((folder / "iwr-result.bin").read_bytes())
    struct.pack_into("<I", original, 88, 5000)
    words[15] = zlib.crc32(original)
    (folder / "iwr-result.bin").write_bytes(original)
    (folder / "iwr-slot-clock.bin").write_bytes(packet(words, rows))
    held = json.loads((folder / "iwr-held.json").read_text())
    record = held["record"]
    record.update(
        impact_us=5000,
        anchor_us=6000,
        start_tick=200600000,
        done_tick=200620000,
        snapshot_tick=209000000,
        result_crc32=zlib.crc32(original),
    )
    raw = struct.pack("<4s19I", b"OFR1", *record.values())
    raw += struct.pack("<I", zlib.crc32(raw))
    (folder / "iwr-clock.bin").write_bytes(raw)
    held.update(
        packet_b64=base64.b64encode(raw).decode(),
        result_b64=base64.b64encode(original).decode(),
        connection="same-connection",
    )
    result = json.loads((folder / "RESULT.json").read_text())
    observations, exchanges = [], []
    for sequence, tick in ((10, 210000000), (11, 211000000)):
        reply = dict(
            build="a" * 64,
            request=f"{sequence:016x}",
            boot="aabbccddeeff0011",
            seq=sequence,
            rx_tick=tick,
            tx_tick=tick + 20000,
            tick_hz=200000000,
            frame_seq=96,
        )
        before, after = 1000000000 + tick * 5 - 100000, 1000000000 + tick * 5 + 200000
        observation = dict(
            reply=reply,
            before_ns=before,
            after_ns=after,
            cli_after_ns=after + 10000,
            host_boot=held["host_boot"],
            connection=held["connection"],
        )
        observations.append(observation)
        compact = struct.pack(
            "<4s9I",
            b"OFC2",
            0,
            sequence,
            0xAABBCCDD,
            0xEEFF0011,
            sequence,
            tick,
            tick + 20000,
            200000000,
            96,
        )
        compact += struct.pack("<I", zlib.crc32(compact))
        exchanges.append(
            dict(
                command=f"triggerLog cp 00000000 {sequence:08x} {sequence:08x}",
                before_ns=before,
                packet_complete_ns=after,
                cli_ready_ns=after + 10000,
                received_b64=base64.b64encode(compact + b"\nDone\nl3dump:/>").decode(),
            )
        )
    held["clock_observations"] = observations
    result.update(
        iwr_exchanges=exchanges,
        iwr_notice_start_index=0,
        iwr_trigger_observation={
            **result["iwr_trigger_observation"],
            "notice_source": "triggered_line",
            "notice_read_index": 0,
            "host_received_mono_ns": 2023500000,
        },
        iwr_notices=[
            dict(
                before_ns=2023400000,
                after_ns=2023600000,
                notice_ns=2023500000,
                error=None,
                received_b64=base64.b64encode(b"Triggered\n").decode(),
                reads=[dict(received_ns=2023500000, bytes_total=10)],
            )
        ],
    )
    write(folder / "iwr-held.json", held)
    write(folder / "RESULT.json", result)
    return folder, held, result


def test_operator_summary_reports_conditional_D_N_and_own_anchor_not_fixed_width(tmp_path):
    timed_fixture(tmp_path)
    report = native_run_coverage(tmp_path)
    chain = report["attempts"][0]["timing_chain"]
    assert chain["D"]["bounds_ns"][0] < 21000000 < chain["D"]["bounds_ns"][1]
    assert chain["iwr_impact_slot"]["wire_index"] == 1
    mapped = chain["iwr_impact_slot"]["host_interval"]
    assert (
        mapped["conditional_mono_interval_ns"][0]
        < 2003000000
        < mapped["conditional_mono_interval_ns"][1]
    )
    assert 100000 < mapped["interval_width_ns"] < 500000
    assert chain["N"]["boundaries"]["notice_enqueue_tick"]["bounds_ns"][0] > 0
    assert chain["H"]["status"] == "unavailable"
    detail = next(
        row["detail"] for row in report["sections"] if row["label"].endswith("timing chain")
    )
    assert "21." in detail and "assume" in detail and "physical" in detail


@pytest.mark.parametrize(
    "fault",
    [
        "anchor",
        "probe_bytes",
        "probe_prefix",
        "connection",
        "notice_bytes",
        "polled",
        "probe_missing",
    ],
)
def test_mismatched_or_absent_witnesses_refuse_only_derived_timing(tmp_path, fault):
    folder, held, result = timed_fixture(tmp_path)
    if fault == "anchor":
        held["record"]["start_tick"] += 1
        raw = struct.pack("<4s19I", b"OFR1", *held["record"].values())
        raw += struct.pack("<I", zlib.crc32(raw))
        held["packet_b64"] = base64.b64encode(raw).decode()
        (folder / "iwr-clock.bin").write_bytes(raw)
    elif fault == "probe_bytes":
        result["iwr_exchanges"][0]["received_b64"] = base64.b64encode(b"corrupt").decode()
    elif fault == "probe_prefix":
        row = result["iwr_exchanges"][0]
        row["received_b64"] = base64.b64encode(
            b"arbitrary noise" + base64.b64decode(row["received_b64"])
        ).decode()
    elif fault == "connection":
        held["clock_observations"][1]["connection"] = "neighbor"
    elif fault == "notice_bytes":
        result["iwr_notices"][0]["received_b64"] = base64.b64encode(b"noise\n").decode()
    elif fault == "polled":
        result["iwr_trigger_observation"]["notice_source"] = "polled_latch"
    else:
        held.pop("clock_observations")
    write(folder / "iwr-held.json", held)
    write(folder / "RESULT.json", result)
    component = native_run_coverage(tmp_path)["attempts"][0]["components"]["iwr"]
    assert component["status"] == "available"
    chain = component["timing_chain"]
    assert chain["D"]["status"] == (
        "refused" if fault == "anchor" else "conditional_software_counter_only"
    )
    assert chain["N"]["status"] == (
        "unavailable" if fault in {"polled", "probe_missing"} else "refused"
    )


def test_checked_mapper_port_matches_sealed_helper_for_wrap_and_rate_bounds(tmp_path):
    package = (
        Path(__file__).parents[2]
        / "research/enclosure-startup-handoff-2026-11-09/package/normal-slot-admitted-001/clock_evidence.py"
    )
    if not package.is_file():
        pytest.skip("sealed reference helper unavailable; independent wire tests still run")
    import sys

    spec = importlib.util.spec_from_file_location("reference_clock_evidence", package)
    reference = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = reference
    spec.loader.exec_module(reference)
    reply = dict(
        build="a" * 64,
        request="1" * 16,
        boot="2" * 16,
        seq=1,
        rx_tick=(1 << 32) - 100,
        tx_tick=100,
        tick_hz=200000000,
        frame_seq=1,
    )
    host = dict(
        before_ns=1000000000, after_ns=1001000000, host_boot="host", connection="connection"
    )
    actual = ProbeObservation(ProbeReply(**reply), **host)
    expected = reference.ProbeObservation(reference.ProbeReply(**reply), **host)
    for tick in (0, 200, (1 << 32) - 1000):
        arguments = dict(
            target_epoch=("a" * 64, "2" * 16),
            rate_hz_bounds=(199980000, 200020000),
            max_distance_ns=8000000000,
        )
        assert map_tick([actual], tick, **arguments) == reference.map_tick(
            [expected], tick, **arguments
        )
    second_reply = {**reply, "request": "3" * 16, "seq": 2, "rx_tick": 220000, "tx_tick": 220200}
    second_host = {**host, "before_ns": 1001010000, "after_ns": 1002010000}
    actual_second = ProbeObservation(ProbeReply(**second_reply), **second_host)
    expected_second = reference.ProbeObservation(
        reference.ProbeReply(**second_reply), **second_host
    )
    assert map_tick([actual, actual_second], 200, **arguments) == reference.map_tick(
        [expected, expected_second], 200, **arguments
    )
    for fault in ("intersection", "nonce", "sequence", "connection"):
        bad_reply, bad_host = dict(second_reply), dict(second_host)
        if fault == "intersection":
            bad_host.update(before_ns=1011010000, after_ns=1012010000)
        elif fault == "nonce":
            bad_reply["request"] = reply["request"]
        elif fault == "sequence":
            bad_reply["seq"] = 3
        else:
            bad_host["connection"] = "neighbor"
        with pytest.raises(ValueError):
            map_tick(
                [actual, ProbeObservation(ProbeReply(**bad_reply), **bad_host)], 200, **arguments
            )
        with pytest.raises(ValueError):
            reference.map_tick(
                [
                    expected,
                    reference.ProbeObservation(reference.ProbeReply(**bad_reply), **bad_host),
                ],
                200,
                **arguments,
            )


def test_host_chain_keeps_S_write_and_post_dispatch_log_distinct_and_negative_lower_bound():
    notice = {"host_received_mono_ns": 100, "notice_source": "triggered_line"}
    result = {"iwr_trigger_observation": notice}
    ops = {
        "status": "available",
        "software_trigger_command": {"started_mono_ns": 200, "flush_return_mono_ns": 400},
        "software_write_verified": True,
        "gpio_audit": {"captures": [{"pulse": {"rising_ns": 350}}]},
        "request": {"arm_id": "own"},
        "commands": [
            {
                "type": "iwr_capture_request",
                "outcome": "requested",
                "iwr_notice": notice,
                "arm_id": "own",
                "mono_ns": 250,
            }
        ],
        "selected_sample_support": {"history_before_ball_ms": 30.25},
    }
    chain = attempt_chain(result, {"iwr": {}, "ops": ops})
    assert chain["H"]["value_ns"] == 100
    assert chain["H"]["host_observation_to_post_dispatch_log_ns"] == 150
    assert chain["software_request_to_gpio"]["bounds_ns"] == [-50, 150]
    assert chain["history_before_ball_ms"]["value_ms"] == 30.25


@pytest.mark.parametrize("corrupt_serial_time", [False, True])
def test_actual_manual_producer_serial_time_proof_controls_software_request_bounds(
    tmp_path, monkeypatch, corrupt_serial_time
):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1] / "scripts/hardware-test"))
    from test_manual_sensor_control import Collector, FakeRig, SessionFiles, manual_attempt

    folder = tmp_path / "native-sync/owner/attempt-001"
    folder.parent.mkdir(parents=True)
    rig = FakeRig(folder / "ops-camera")
    result = manual_attempt(
        Collector(rig.actions),
        SessionFiles(folder.parent, cooperative=True),
        folder,
        rig=rig,
        sleep=lambda _: None,
    )
    radar = folder / "ops-camera"
    (radar / "ops.jsonl").write_text(json.dumps(rig.radar.last_hardware_capture_evidence) + "\n")
    (radar / "ops-summary.jsonl").write_text(
        json.dumps(result["ops_camera_control"]["ops_summary"]) + "\n"
    )
    serial = {
        "type": "write",
        "bytes_base64": "UyEN",
        "written_bytes": 3,
        "before_ns": 250 if corrupt_serial_time else 302,
        "after_ns": 308,
    }
    (radar / "ops-serial.jsonl").write_text(json.dumps(serial) + "\n")
    item = native_run_coverage(tmp_path)["attempts"][0]
    proof = item["components"]["ops"]["software_write_timing_join"]
    assert proof["status"] == ("refused" if corrupt_serial_time else "available")
    delay = item["timing_chain"]["software_request_to_gpio"]
    assert delay["status"] == ("unavailable" if corrupt_serial_time else "available")
    if not corrupt_serial_time:
        assert delay["bounds_ns"] == [80, 100]


def test_fresh_camera_bracket_gap_and_own_model_disagreement_are_disclosed_without_correction():
    from types import SimpleNamespace

    import numpy as np

    from openflight.timing_coverage import fresh_full_shot_coverage, timing_coverage_report

    stamps = 1000000000 + np.arange(20) * 3000000
    stamps[6:] += 3000000
    contact = float((stamps[5] + stamps[6]) / 2e9)
    archive = {
        "frames": np.zeros((20, 2, 2), dtype=np.uint8),
        "sensor_timestamp_ns": stamps,
        "host_timestamp_ns": stamps + 100,
        "pre_trigger_count": np.int32(10),
        "_capture_npz_sha256": "own-raw-digest",
    }
    processing = {
        "club_delivery": {
            "clock": "sensor_timestamp_ns",
            "impact_frame": 5,
            "contact_t_s": contact,
            "contact_source": "model",
            "head_positions": [{"t_s": float(stamps[3]) / 1e9}, {"t_s": float(stamps[4]) / 1e9}],
        },
        "ball_estimate": {
            "n_points": 3,
            "first_frame": 8,
            "last_frame": 10,
            "timestamp_source": "sensor_timestamp_ns",
        },
    }
    fresh = fresh_full_shot_coverage(
        SimpleNamespace(shot_number=1, camera_fusion_session_uuid="session"),
        {"camera_fusion_processing": processing},
        archive,
    )
    pilot = fresh["camera"]["pilot_support"]
    assert pilot["bracket_interval_ns"] == 6000000
    assert pilot["local_interval_median_ns"] == 3000000
    assert pilot["bracket_to_local_median_ratio"] == 2
    assert pilot["precontact_head_positions"] == 2
    other = {"club_delivery": {"clock": "sensor_timestamp_ns", "contact_t_s": contact - 0.001}}
    report = {
        "session_uuid": "session",
        "shot_number": 1,
        "stages": {
            "full_shot": {"timing_coverage": fresh},
            "camera": {
                "recorded_context": {"capture_npz_sha256": "own-raw-digest", "replay": other}
            },
        },
    }
    ledger = timing_coverage_report([{"type": "session_start", "session_uuid": "session"}], report)
    assert ledger["contact_model_comparison"]["full_minus_standalone_ms"] == pytest.approx(1)
    assert ledger["contact_model_comparison"]["winner"] is None
    assert fresh["camera"]["selection"]["contact_t_s"] == contact


@pytest.mark.parametrize("fresh_hash", ["own-archive", "neighbor-archive"])
def test_fresh_camera_support_requires_exact_native_archive_digest(
    tmp_path, monkeypatch, fresh_hash
):
    from openflight import native_timing_coverage
    from openflight.timing_coverage import timing_coverage_report

    monkeypatch.setattr(
        native_timing_coverage,
        "selected_native_coverage",
        lambda *_args: {
            "status": "reported",
            "components": {"camera": {"archive_sha256": "own-archive"}},
            "timing_chain": {},
        },
    )
    report = {
        "session_uuid": "session",
        "shot_number": 1,
        "stages": {
            "full_shot": {
                "timing_coverage": {
                    "session_uuid": "session",
                    "shot_number": 1,
                    "camera": {
                        "capture_npz_sha256": fresh_hash,
                        "pilot_support": {"marker": "fresh-own-producer"},
                    },
                }
            }
        },
    }
    ledger = timing_coverage_report(
        [{"type": "session_start", "session_uuid": "session"}], report, native_run_root=tmp_path
    )
    camera = ledger["native_journal_join"]["timing_chain"]["camera_support"]
    assert camera["status"] == ("reported" if fresh_hash == "own-archive" else "refused")
